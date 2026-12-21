from django.db import migrations, models


class Migration(migrations.Migration):
    """Keep deployment/file result status vocabularies independent of task timeouts."""

    dependencies = [('devops', '0050_task_unknown_status')]

    operations = [
        migrations.AlterField(
            model_name='deploymentresult',
            name='status',
            field=models.CharField(choices=[
                ('pending', '等待执行'), ('running', '执行中'), ('success', '执行成功'),
                ('failed', '执行失败'), ('blocked', '已拦截'),
            ], default='pending', max_length=20),
        ),
        migrations.AlterField(
            model_name='filedistributionresult',
            name='status',
            field=models.CharField(choices=[
                ('pending', '等待执行'), ('running', '执行中'), ('success', '执行成功'),
                ('failed', '执行失败'), ('blocked', '已拦截'),
            ], default='pending', max_length=20),
        ),
    ]
