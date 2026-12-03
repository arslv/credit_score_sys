"""Проверки человека из прошлых заявок (решение владельца 03.12.2026): действие
аудита view_client — сотрудник смотрел проверки человека по всем его заявкам
(профиль клиента или прошлые проверки в карточке заявки). Сами проверки не
копируются: карточка читает их из других заявок человека
(app/engine/person_checks.py), новых таблиц нет.

Revision ID: 0029
Revises: 0028
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0029"
down_revision: Union[str, None] = "0028"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIONS_0028 = (
    "'view_application', 'view_document', 'view_credit_report', 'change_ruleset', 'export', "
    "'login', 'login_failed', 'logout', 'lift_freeze', 'mark_false_positive', "
    "'manage_employee', 'manage_reference', 'retry_check', "
    "'import_data', 'link_contract', "
    "'fssp_search_started', 'fssp_code_submitted', 'fedresurs_manual_check', 'change_setting', "
    "'request_bki_report', 'create_application', 'edit_application', 'delete_application'"
)


def upgrade() -> None:
    op.drop_constraint("ck_audit_log_action", "audit_log", type_="check")
    op.create_check_constraint(
        "ck_audit_log_action", "audit_log", f"action IN ({_ACTIONS_0028}, 'view_client')",
    )


def downgrade() -> None:
    # Записи аудита не удаляем (правило 1 CLAUDE.md): откат невозможен, пока они есть.
    op.drop_constraint("ck_audit_log_action", "audit_log", type_="check")
    op.create_check_constraint("ck_audit_log_action", "audit_log", f"action IN ({_ACTIONS_0028})")
