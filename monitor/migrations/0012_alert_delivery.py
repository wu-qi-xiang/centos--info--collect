from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('monitor', '0011_alertnotificationconfig_alertmanager'), ('devops', '0049_command_result')]
    operations = [migrations.CreateModel(name='AlertDelivery', fields=[
        ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        ('route', models.CharField(max_length=24)),
        ('channel_id', models.PositiveIntegerField()),
        ('phase', models.CharField(max_length=20)),
        ('state', models.CharField(max_length=16, default='pending')),
        ('attempts', models.PositiveIntegerField(default=0)),
        ('due', models.DateTimeField(db_index=True)),
        ('created', models.DateTimeField(auto_now_add=True)),
        ('event', models.ForeignKey(on_delete=models.CASCADE, to='devops.alertevent')),
    ], options={'unique_together': {('event', 'route', 'channel_id', 'phase')}})]
