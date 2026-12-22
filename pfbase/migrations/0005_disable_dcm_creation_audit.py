from django.db import migrations


AUDITED_TABLES = (
    'documents',
    'indicators',
    'records',
    'record_indicator_values',
    'record_history',
)


def audit_triggers(events):
    return '\n'.join(
        f'DROP TRIGGER dcm_change_audit ON dcm.{table};\n'
        f'CREATE TRIGGER dcm_change_audit AFTER {events} ON dcm.{table}\n'
        '    FOR EACH ROW EXECUTE FUNCTION stm.log_dcm_change();'
        for table in AUDITED_TABLES
    )


class Migration(migrations.Migration):
    dependencies = [('pfbase', '0004_securityevent_dcm_audit')]

    operations = [
        migrations.RunSQL(
            audit_triggers('UPDATE OR DELETE'),
            audit_triggers('INSERT OR UPDATE OR DELETE'),
        ),
    ]
