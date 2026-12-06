from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("transactionmanagement", "0002_auditevent_paymentoperation_requestid_and_more")]

    operations = [
        migrations.AddField(
            model_name="paymentoperation",
            name="channel",
            field=models.CharField(
                blank=True,
                choices=[("ATM", "ATM"), ("OFFICE", "Office")],
                max_length=10,
                null=True,
            ),
        ),
    ]
