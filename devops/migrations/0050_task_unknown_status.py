from django.db import migrations, models


class Migration(migrations.Migration):
    """Add timeout states without rewriting or constraining historical rows."""

    dependencies = [('devops', '0049_command_result')]

    operations = [
        migrations.AlterField(
            model_name='commandexecution',
            name='status',
            field=models.CharField(choices=[
                ('pending', '等待执行'), ('running', '执行中'), ('success', '执行成功'),
                ('failed', '执行失败'), ('blocked', '已拦截'), ('unknown', '结果未知'),
            ], default='pending', max_length=20),
        ),
        migrations.AlterField(
            model_name='batchtask',
            name='status',
            field=models.CharField(choices=[
                ('pending', '等待执行'), ('running', '执行中'), ('success', '全部成功'),
                ('partial', '部分成功'), ('failed', '全部失败'), ('blocked', '已拦截'),
                ('unknown', '结果未知'),
            ], default='pending', max_length=20),
        ),
        migrations.AlterField(
            model_name='batchtaskresult',
            name='status',
            field=models.CharField(choices=[
                ('pending', '等待执行'), ('running', '执行中'), ('success', '执行成功'),
                ('failed', '执行失败'), ('blocked', '已拦截'), ('unknown', '结果未知'),
            ], default='pending', max_length=20),
        ),
    ]
