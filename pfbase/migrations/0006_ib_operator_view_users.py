from django.db import migrations


def grant_user_view(apps, schema_editor):
    alias = schema_editor.connection.alias
    Group = apps.get_model('auth', 'Group')
    group = Group.objects.using(alias).filter(name='IB operators').first()
    if group is None:
        return
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')
    content_type, _ = ContentType.objects.using(alias).get_or_create(app_label='pfbase', model='user')
    permission, _ = Permission.objects.using(alias).get_or_create(
        content_type=content_type, codename='view_user', defaults={'name': 'Can view STM User'},
    )
    group.permissions.add(permission)


class Migration(migrations.Migration):
    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('pfbase', '0005_disable_dcm_creation_audit'),
    ]

    operations = [migrations.RunPython(grant_user_view, migrations.RunPython.noop)]
