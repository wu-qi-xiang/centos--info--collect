from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('devops', '0048_runbook_health_verification')]
    operations = [
        migrations.AddField('commandexecution', 'exit_code', models.BigIntegerField(null=True, blank=True)),
        migrations.AddField('commandexecution', 'failure_kind', models.CharField(max_length=24, blank=True, default='')),
    ]
