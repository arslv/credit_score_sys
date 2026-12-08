/*
 * Патч CRM (lk dialog) — обмен со скорингом DIALOG. Источник: декомпиляция
 * CFR + правки scoring-patch-1..4; этот файл — scoring-patch-5 (08.12.2026).
 *
 * Что нового в patch-5:
 *  1. Правки в lk dialog доходят до скоринга сами. Раз в
 *     external-scoring.watch-delay-ms (по умолчанию 30 с) собираем тело
 *     /scoring по заказам «на рассмотрении» и сравниваем с отправленным в
 *     прошлый раз (хеш). Изменилось — отправляем заново. Первый проход после
 *     старта только запоминает (без отправки). Заказы старше
 *     external-scoring.watch-days (30 дней) не смотрим.
 *  2. Поручитель — с датой рождения, паспортом и адресом (как у заявителя).
 *  3. Супруг(а) — блок spouse (customer_spouse, иначе родственник со
 *     статусом spouse): ФИО, телефон, дата рождения.
 * Чужие классы CRM не меняются — только этот.
 */
package com.slinvest.slinvestapi.service.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.slinvest.slinvestapi.config.ExternalScoringProperties;
import com.slinvest.slinvestapi.entity.CustomerCredit;
import com.slinvest.slinvestapi.entity.CustomerDocument;
import com.slinvest.slinvestapi.entity.CustomerIncome;
import com.slinvest.slinvestapi.entity.CustomerOrderGuarantor;
import com.slinvest.slinvestapi.entity.CustomerProfile;
import com.slinvest.slinvestapi.entity.CustomerSpouse;
import com.slinvest.slinvestapi.entity.Media;
import com.slinvest.slinvestapi.entity.Order;
import com.slinvest.slinvestapi.exception.ResourceNotFoundException;
import com.slinvest.slinvestapi.model.enums.DocumentTypeEnum;
import com.slinvest.slinvestapi.model.enums.MediaTypeEnum;
import com.slinvest.slinvestapi.model.integration.NewOrderNotificationRequest;
import com.slinvest.slinvestapi.model.integration.PassportRecognitionResult;
import com.slinvest.slinvestapi.model.integration.ScoringResultCallback;
import com.slinvest.slinvestapi.repository.CustomerCreditRepository;
import com.slinvest.slinvestapi.repository.CustomerIncomeRepository;
import com.slinvest.slinvestapi.repository.MediaRepository;
import com.slinvest.slinvestapi.repository.OrderRepository;
import com.slinvest.slinvestapi.service.ExternalScoringService;
import jakarta.persistence.EntityManager;
import jakarta.persistence.PersistenceContext;
import jakarta.persistence.criteria.CriteriaBuilder;
import jakarta.persistence.criteria.CriteriaQuery;
import jakarta.persistence.criteria.Root;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.client.ClientHttpRequestFactory;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.orm.jpa.JpaTransactionManager;
import org.springframework.scheduling.annotation.Async;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.util.StringUtils;
import org.springframework.web.client.RestClient;

@Service
public class ExternalScoringServiceImpl
implements ExternalScoringService {
    private static final Logger log = LoggerFactory.getLogger(ExternalScoringServiceImpl.class);
    private static final DateTimeFormatter PASSPORT_DATE = DateTimeFormatter.ofPattern("dd.MM.yyyy");
    private static final ObjectMapper JSON = new ObjectMapper().findAndRegisterModules();
    private final ExternalScoringProperties props;
    private final OrderRepository orderRepository;
    private final MediaRepository mediaRepository;
    private final CustomerIncomeRepository customerIncomeRepository;
    private final CustomerCreditRepository customerCreditRepository;

    // patch-5: что последним отправили на /scoring по каждому заказу (хеш тела).
    private final Map<Integer, String> sentHashes = new ConcurrentHashMap<Integer, String>();
    private volatile boolean watchSeeded = false;

    @PersistenceContext
    private EntityManager entityManager;

    @Autowired
    private ObjectProvider<PlatformTransactionManager> transactionManagers;

    @Value("${external-scoring.watch-days:30}")
    private int watchDays;

    @Override
    @Async
    @Transactional(readOnly=true)
    public void notifyNewWebsiteOrder(Integer orderId) {
        if (!this.props.isEnabled() || !StringUtils.hasText((String)this.props.getNewOrderUrl())) {
            return;
        }
        try {
            Order order = this.orderRepository.findById(orderId).orElse(null);
            if (order == null) {
                return;
            }
            CustomerProfile customer = order.getCustomer();
            List<String> photos = this.passportPhotoLinks(customer.getId());
            if (photos.isEmpty()) {
                log.info("Скоринг №1: у заявки {} нет фотографий паспорта, уведомление не отправлено", (Object)orderId);
                return;
            }
            NewOrderNotificationRequest body = NewOrderNotificationRequest.builder().orderId(order.getId()).lastName(customer.getLastName()).firstName(customer.getFirstName()).fatherName(customer.getFatherName()).phone(customer.getPhone()).passportPhotos(photos).build();
            this.post(this.props.getNewOrderUrl(), body);
            log.info("Скоринг №1: отправлено уведомление о новой заявке {}", (Object)orderId);
        }
        catch (Exception e) {
            log.warn("Скоринг №1: не удалось уведомить партнёра по заявке {}: {}", (Object)orderId, (Object)e.getMessage());
        }
    }

    @Override
    @Async
    @Transactional(readOnly=true)
    public void requestScoring(Integer orderId) {
        if (!this.props.isEnabled() || !StringUtils.hasText((String)this.props.getScoringUrl())) {
            return;
        }
        try {
            Order order = this.orderRepository.findById(orderId).orElse(null);
            if (order == null) {
                return;
            }
            if (!this.isOnReview(order)) {
                this.sentHashes.remove(orderId);
                this.notifyStatus(order);
                return;
            }
            LinkedHashMap<String, Object> body = this.scoringBody(order);
            this.post(this.props.getScoringUrl(), body);
            this.sentHashes.put(orderId, ExternalScoringServiceImpl.hash(body));
            log.info("Скоринг №3: отправлен запрос на скоринг заявки {}", (Object)orderId);
        }
        catch (Exception e) {
            log.warn("Скоринг №3: не удалось отправить заявку {} на скоринг: {}", (Object)orderId, (Object)e.getMessage());
        }
    }

    /**
     * patch-5: правки заказа, клиента, поручителя, супруга в lk dialog — в
     * скоринг без повторного «Рассмотреть». Тело /scoring по заказам «на
     * рассмотрении» сравнивается с отправленным; изменилось — шлём заново.
     */
    @Scheduled(fixedDelayString="${external-scoring.watch-delay-ms:30000}", initialDelayString="${external-scoring.watch-initial-delay-ms:60000}")
    public void watchOrderChanges() {
        if (!this.props.isEnabled() || !StringUtils.hasText((String)this.props.getScoringUrl())) {
            return;
        }
        Map<Integer, LinkedHashMap<String, Object>> bodies;
        try {
            TransactionTemplate tx = new TransactionTemplate(this.transactionManager());
            tx.setReadOnly(true);
            bodies = tx.execute(status -> this.collectOnReviewBodies());
        }
        catch (Exception e) {
            log.warn("Scoring watch: orders not read: {}", (Object)e.getMessage());
            return;
        }
        if (bodies == null) {
            return;
        }
        this.sentHashes.keySet().retainAll(bodies.keySet());
        boolean seeding = !this.watchSeeded;
        for (Map.Entry<Integer, LinkedHashMap<String, Object>> entry : bodies.entrySet()) {
            Integer orderId = entry.getKey();
            try {
                String hash = ExternalScoringServiceImpl.hash(entry.getValue());
                String previous = this.sentHashes.get(orderId);
                if (seeding || previous == null) {
                    this.sentHashes.put(orderId, hash);
                    continue;
                }
                if (previous.equals(hash)) {
                    continue;
                }
                this.post(this.props.getScoringUrl(), entry.getValue());
                this.sentHashes.put(orderId, hash);
                log.info("Scoring: order {} changed in CRM, resent to scoring", (Object)orderId);
            }
            catch (Exception e) {
                log.warn("Scoring watch: order {} not resent: {}", (Object)orderId, (Object)e.getMessage());
            }
        }
        this.watchSeeded = true;
    }

    private Map<Integer, LinkedHashMap<String, Object>> collectOnReviewBodies() {
        CriteriaBuilder cb = this.entityManager.getCriteriaBuilder();
        CriteriaQuery<Order> query = cb.createQuery(Order.class);
        Root<Order> root = query.from(Order.class);
        Integer onReview = com.slinvest.slinvestapi.model.enums.OrderStatusTypeEnum.ON_REVIEW.getEntity().getId();
        Instant since = Instant.now().minus(Math.max(1, this.watchDays), ChronoUnit.DAYS);
        query.select(root).where(
            cb.equal(root.get("statusType").get("id"), onReview),
            cb.greaterThanOrEqualTo(root.<Instant>get("createdAt"), since)
        ).orderBy(cb.desc(root.get("id")));
        List<Order> orders = this.entityManager.createQuery(query).setMaxResults(500).getResultList();
        LinkedHashMap<Integer, LinkedHashMap<String, Object>> result = new LinkedHashMap<Integer, LinkedHashMap<String, Object>>();
        for (Order order : orders) {
            try {
                result.put(order.getId(), this.scoringBody(order));
            }
            catch (Exception e) {
                log.warn("Scoring watch: order {} body not built: {}", (Object)order.getId(), (Object)e.getMessage());
            }
        }
        return result;
    }

    private PlatformTransactionManager transactionManager() {
        PlatformTransactionManager unique = this.transactionManagers.getIfUnique();
        if (unique != null) {
            return unique;
        }
        return this.transactionManagers.orderedStream()
            .filter(m -> m instanceof JpaTransactionManager)
            .findFirst()
            .orElseThrow(() -> new IllegalStateException("no JPA transaction manager"));
    }

    private boolean isOnReview(Order order) {
        return order.getStatusType() == null || order.getStatusType().getId().equals(com.slinvest.slinvestapi.model.enums.OrderStatusTypeEnum.ON_REVIEW.getEntity().getId());
    }

    private LinkedHashMap<String, Object> scoringBody(Order order) {
        CustomerProfile customer = order.getCustomer();
        LinkedHashMap<String, Object> body = new LinkedHashMap<String, Object>();
        body.put("orderId", order.getId());
        body.put("productCategory", order.getProductCategory() != null ? order.getProductCategory().getName() : null);
        body.put("price", order.getProductPrice());
        body.put("firstPayment", order.getFirstPayAmount());
        body.put("period", order.getPeriod());
        if (order.getMerging() != null && order.getMerging().signum() >= 0) body.put("markup", order.getMerging());
        if (order.getTotalPrice() != null && order.getTotalPrice().signum() > 0) body.put("totalPrice", order.getTotalPrice());
        if (order.getMonthly() != null && order.getMonthly().signum() > 0) body.put("monthlyPayment", order.getMonthly());
        if (order.getPartner() != null) body.put("partner", order.getPartner().getName());
        if (order.getSalePoint() != null) body.put("salePoint", order.getSalePoint().getName());
        if (order.getProductType() != null) body.put("productType", order.getProductType() == com.slinvest.slinvestapi.model.enums.ProductType.SERVICE ? "Услуга" : "Товар");
        body.put("clientIncome", this.totalIncome(customer.getId()));
        body.put("otherCreditPayments", this.totalCreditPayments(customer.getId()));
        body.put("bkiConsent", Boolean.TRUE.equals(order.getBkiConsent()));
        body.put("guarantors", this.guarantorData(order));
        body.put("applicant", this.applicantData(customer));
        body.put("employment", this.employmentData(customer));
        body.put("contacts", this.contactsData(customer));
        Map<String, Object> spouse = this.spouseData(customer);
        if (spouse != null) body.put("spouse", spouse);
        return body;
    }

    private static String hash(Object body) throws Exception {
        byte[] json = JSON.writeValueAsBytes(body);
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(json));
    }

    @Override
    @Transactional
    public void applyPassportRecognition(PassportRecognitionResult result) {
        Order order = (Order)this.orderRepository.findById(result.getOrderId()).orElseThrow(() -> new ResourceNotFoundException("Заявка не найдена: " + result.getOrderId()));
        CustomerProfile customer = order.getCustomer();
        if (StringUtils.hasText((String)result.getLastName())) {
            customer.setLastName(result.getLastName());
        }
        if (StringUtils.hasText((String)result.getFirstName())) {
            customer.setFirstName(result.getFirstName());
        }
        if (StringUtils.hasText((String)result.getFatherName())) {
            customer.setFatherName(result.getFatherName());
        }
        if (result.getBirthDate() != null) {
            customer.setBornAt(result.getBirthDate());
        }
        this.applyPassportDocument(customer, result);
        log.info("Скоринг: карточка клиента {} заполнена по результату распознавания (заявка {})", (Object)customer.getId(), (Object)order.getId());
    }

    @Override
    @Transactional
    public void applyScoringResult(ScoringResultCallback result) {
        Order order = (Order)this.orderRepository.findById(result.getOrderId()).orElseThrow(() -> new ResourceNotFoundException("Заявка не найдена: " + result.getOrderId()));
        order.setExternalScoringStatus(result.getStatus());
        order.setExternalScoringScore(result.getScore());
        order.setExternalScoringReason(result.getReason());
        order.setExternalScoringAt(Instant.now());
        this.orderRepository.save(order);
        log.info("Скоринг: по заявке {} получен вердикт status={}, score={}", new Object[]{order.getId(), result.getStatus(), result.getScore()});
    }

    private void applyPassportDocument(CustomerProfile customer, PassportRecognitionResult result) {
        String serialAndNumber = ExternalScoringServiceImpl.joinSerialNumber(result.getPassportSeries(), result.getPassportNumber());
        HashMap<String, String> data = new HashMap<String, String>();
        if (StringUtils.hasText((String)serialAndNumber)) {
            data.put("serial_and_number", serialAndNumber);
        }
        if (StringUtils.hasText((String)result.getIssuedBy())) {
            data.put("issue_authority", result.getIssuedBy());
        }
        if (result.getIssuedDate() != null) {
            data.put("issue_date", result.getIssuedDate().format(PASSPORT_DATE));
        }
        if (StringUtils.hasText((String)result.getDivisionCode())) {
            data.put("division_code", result.getDivisionCode());
        }
        if (StringUtils.hasText((String)result.getRegistrationAddress())) {
            data.put("registration_address", result.getRegistrationAddress());
        }
        if (data.isEmpty()) {
            return;
        }
        Optional<CustomerDocument> existing = customer.getDocuments() == null ? Optional.empty() : customer.getDocuments().stream().filter(d -> d.getDeletedAt() == null).filter(d -> d.getType() != null && d.getType().getId().equals(DocumentTypeEnum.PASSPORT.getEntity().getId())).findFirst();
        CustomerDocument passport = existing.orElseGet(() -> {
            CustomerDocument created = new CustomerDocument();
            created.setCustomer(customer);
            created.setType(DocumentTypeEnum.PASSPORT.getEntity());
            created.setData(new HashMap<String, Object>());
            if (customer.getDocuments() != null) {
                customer.getDocuments().add(created);
            }
            return created;
        });
        HashMap<String, Object> merged = passport.getData() == null ? new HashMap<String, Object>() : new HashMap<String, Object>(passport.getData());
        merged.putAll(data);
        passport.setData(merged);
        if (StringUtils.hasText((String)serialAndNumber)) {
            passport.setValue(serialAndNumber);
        } else if (passport.getValue() == null) {
            passport.setValue("");
        }
    }

    private List<String> passportPhotoLinks(Integer customerId) {
        List<Media> media = this.mediaRepository.findAllByTargetIdAndType(customerId, MediaTypeEnum.CUSTOMER_FRONT_PASSPORT.typeName);
        String base = StringUtils.trimTrailingCharacter((String)this.props.getFileEndpointPath(), (char)'/');
        return media.stream().map(Media::getUrl).filter(StringUtils::hasText).map(url -> base + "/media/" + url).collect(Collectors.toList());
    }

    private BigDecimal totalIncome(Integer customerId) {
        return this.customerIncomeRepository.findAllByCustomer_IdAndDeletedAtIsNull(customerId).stream().map(ExternalScoringServiceImpl::incomeValue).reduce(BigDecimal.ZERO, BigDecimal::add);
    }

    private static BigDecimal incomeValue(CustomerIncome income) {
        if (income.getMax() != null) {
            return income.getMax();
        }
        return income.getMin() != null ? income.getMin() : BigDecimal.ZERO;
    }

    private BigDecimal totalCreditPayments(Integer customerId) {
        return this.customerCreditRepository.findAllByCustomer_IdAndDeletedAtIsNull(customerId).stream().map(CustomerCredit::getMonthPaymentAmount).filter(v -> v != null).reduce(BigDecimal.ZERO, BigDecimal::add);
    }

    // patch-5: поручитель — как заявитель (ФИО, телефон, дата рождения,
    // паспорт, адрес регистрации) + доход и платежи по кредитам.
    private List<Map<String, Object>> guarantorData(Order order) {
        if (order.getGuarantors() == null || order.getGuarantors().isEmpty()) {
            return List.of();
        }
        ArrayList<Map<String, Object>> result = new ArrayList<Map<String, Object>>();
        for (CustomerOrderGuarantor link : order.getGuarantors()) {
            CustomerProfile g = link.getGuarantor();
            if (g == null) continue;
            LinkedHashMap<String, Object> data = this.applicantData(g);
            data.put("income", this.totalIncome(g.getId()));
            data.put("otherCreditPayments", this.totalCreditPayments(g.getId()));
            result.add(data);
        }
        return result;
    }

    // patch-5: супруг(а) — из customer_spouse; нет — родственник со статусом spouse.
    private Map<String, Object> spouseData(CustomerProfile customer) {
        CriteriaBuilder cb = this.entityManager.getCriteriaBuilder();
        CriteriaQuery<CustomerSpouse> query = cb.createQuery(CustomerSpouse.class);
        Root<CustomerSpouse> root = query.from(CustomerSpouse.class);
        query.select(root).where(
            cb.equal(root.get("customer").get("id"), customer.getId()),
            cb.isNull(root.get("deletedAt"))
        ).orderBy(cb.desc(root.get("id")));
        List<CustomerSpouse> spouses = this.entityManager.createQuery(query).setMaxResults(1).getResultList();
        LinkedHashMap<String, Object> s = new LinkedHashMap<String, Object>();
        if (!spouses.isEmpty()) {
            CustomerSpouse sp = spouses.get(0);
            s.put("lastName", sp.getLastName());
            s.put("firstName", sp.getFirstName());
            s.put("fatherName", sp.getFatherName());
            s.put("phone", sp.getPhone());
            s.put("birthDate", sp.getBornAt() != null ? sp.getBornAt().toString() : null);
            return s;
        }
        if (customer.getFamily() == null) {
            return null;
        }
        for (com.slinvest.slinvestapi.entity.CustomerFamily f : customer.getFamily()) {
            if (f.getDeletedAt() != null || f.getStatusType() == null || !"spouse".equals(f.getStatusType().getName())) {
                continue;
            }
            s.put("lastName", f.getLastName());
            s.put("firstName", f.getFirstname());
            s.put("fatherName", f.getFatherName());
            s.put("phone", f.getPhone());
            s.put("birthDate", f.getBornAt() != null ? f.getBornAt().toString() : null);
            return s;
        }
        return null;
    }

    private LinkedHashMap<String, Object> applicantData(CustomerProfile customer) {
        LinkedHashMap<String, Object> a = new LinkedHashMap<String, Object>();
        a.put("lastName", customer.getLastName());
        a.put("firstName", customer.getFirstName());
        a.put("fatherName", customer.getFatherName());
        a.put("phone", customer.getPhone());
        a.put("birthDate", customer.getBornAt() != null ? customer.getBornAt().toString() : null);
        a.put("birthPlace", customer.getBornPlace());
        if (customer.getDocuments() != null) {
            customer.getDocuments().stream()
                .filter(d -> d.getDeletedAt() == null)
                .filter(d -> d.getType() != null && d.getType().getId().equals(DocumentTypeEnum.PASSPORT.getEntity().getId()))
                .findFirst()
                .ifPresent(d -> {
                    Map<String, Object> data = d.getData() != null ? d.getData() : new HashMap<String, Object>();
                    Object raw = data.get("serial_and_number") != null ? data.get("serial_and_number") : d.getValue();
                    String digits = raw == null ? "" : String.valueOf(raw).replaceAll("[^0-9]", "");
                    if (digits.length() == 10) {
                        a.put("passportSeries", digits.substring(0, 4));
                        a.put("passportNumber", digits.substring(4));
                    }
                    a.put("issuedDate", ExternalScoringServiceImpl.textOrNull(data.get("issue_date")));
                    a.put("issuedBy", ExternalScoringServiceImpl.textOrNull(data.get("issue_authority")));
                    a.put("divisionCode", ExternalScoringServiceImpl.textOrNull(data.get("division_code")));
                    a.put("registrationAddress", ExternalScoringServiceImpl.textOrNull(data.get("registration_address")));
                });
        }
        if (a.get("registrationAddress") == null) {
            a.put("registrationAddress", this.registrationAddress(customer));
        }
        return a;
    }

    private String registrationAddress(CustomerProfile customer) {
        if (customer.getAddresses() == null) {
            return null;
        }
        return customer.getAddresses().stream()
            .filter(x -> x.getDeletedAt() == null)
            .filter(x -> x.getType() != null && "registration".equals(x.getType().getName()))
            .findFirst()
            .map(x -> {
                List<String> parts = new ArrayList<String>();
                for (String p : new String[]{x.getRegion(), x.getCity(), x.getAddress(), x.getCorpus(), x.getBuildNumber()}) {
                    if (p != null && !p.isBlank()) {
                        parts.add(p.trim());
                    }
                }
                return parts.isEmpty() ? null : String.join(", ", parts);
            })
            .orElse(null);
    }

    private Map<String, Object> employmentData(CustomerProfile customer) {
        LinkedHashMap<String, Object> e = new LinkedHashMap<String, Object>();
        if (customer.getActivityType() != null) {
            e.put("type", customer.getActivityType().getName());
        }
        if (customer.getWorks() != null) {
            customer.getWorks().stream()
                .filter(w -> w.getDeletedAt() == null)
                .findFirst()
                .ifPresent(w -> {
                    e.put("employer", w.getCompanyName());
                    e.put("position", w.getWorkPosition());
                });
        }
        return e.isEmpty() ? null : e;
    }

    private List<Map<String, Object>> contactsData(CustomerProfile customer) {
        List<Map<String, Object>> result = new ArrayList<Map<String, Object>>();
        if (customer.getFamily() == null) {
            return result;
        }
        for (com.slinvest.slinvestapi.entity.CustomerFamily f : customer.getFamily()) {
            if (f.getDeletedAt() != null || f.getPhone() == null || f.getPhone().isBlank()) {
                continue;
            }
            String status = f.getStatusType() != null ? f.getStatusType().getName() : null;
            String relation;
            if ("father".equals(status) || "mother".equals(status)) {
                relation = "parent";
            } else if ("brother".equals(status) || "sister".equals(status)) {
                relation = "sibling";
            } else if ("spouse".equals(status)) {
                relation = "spouse";
            } else {
                relation = "relative";
            }
            LinkedHashMap<String, Object> c = new LinkedHashMap<String, Object>();
            String name = (String.valueOf(f.getLastName() == null ? "" : f.getLastName()) + " "
                + f.getFirstname() + " " + (f.getFatherName() == null ? "" : f.getFatherName())).trim();
            c.put("name", name);
            c.put("phone", f.getPhone());
            c.put("relation", relation);
            result.add(c);
        }
        return result;
    }

    private void notifyStatus(Order order) {
        String scoringUrl = this.props.getScoringUrl();
        String url = scoringUrl.replaceFirst("/scoring/?$", "/status");
        if (url.equals(scoringUrl)) {
            return;
        }
        LinkedHashMap<String, Object> body = new LinkedHashMap<String, Object>();
        body.put("orderId", order.getId());
        body.put("status", order.getStatusType().getName());
        body.put("statusLabel", order.getStatusType().getLabel());
        body.put("changedAt", Instant.now().toString());
        this.post(url, body);
        log.info("Scoring: order {} status {} sent", (Object)order.getId(), (Object)order.getStatusType().getName());
    }

    private static String textOrNull(Object value) {
        return value == null ? null : String.valueOf(value);
    }

    private static String joinSerialNumber(String series, String number) {
        String s = StringUtils.hasText((String)series) ? series.trim() : "";
        String n = StringUtils.hasText((String)number) ? number.trim() : "";
        return (s + " " + n).trim();
    }

    private void post(String url, Object body) {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(5000);
        factory.setReadTimeout(15000);
        ((RestClient.RequestBodySpec)((RestClient.RequestBodySpec)RestClient.builder().requestFactory((ClientHttpRequestFactory)factory).build().post().uri(url, new Object[0])).header("Authorization", new String[]{"Bearer " + this.props.getOutboundToken()})).body(body).retrieve().toBodilessEntity();
    }

    public ExternalScoringServiceImpl(ExternalScoringProperties props, OrderRepository orderRepository, MediaRepository mediaRepository, CustomerIncomeRepository customerIncomeRepository, CustomerCreditRepository customerCreditRepository) {
        this.props = props;
        this.orderRepository = orderRepository;
        this.mediaRepository = mediaRepository;
        this.customerIncomeRepository = customerIncomeRepository;
        this.customerCreditRepository = customerCreditRepository;
    }
}
