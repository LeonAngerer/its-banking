import uuid

from django.conf import settings
from django.db import models
from account.dto import CustomerAccounts

class Bank(models.Model):
    """The banking institution."""

    name = models.CharField(max_length=255)
    plz = models.CharField(max_length=20)
    street = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    country = models.CharField(max_length=100)
    bic = models.CharField(max_length=11, unique=True)

    def __str__(self):
        return self.name


class BankBranch(models.Model):
    """A physical location belonging to one bank institution."""

    bank = models.ForeignKey(Bank, on_delete=models.PROTECT, related_name="branches")
    name = models.CharField(max_length=255)
    plz = models.CharField(max_length=20)
    street = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    country = models.CharField(max_length=100)

    def __str__(self):
        return f"{self.name} ({self.bank.name})"


class Person(models.Model):
    """Shared identity data for customers and employees."""

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    plz = models.CharField(max_length=20)
    city = models.CharField(max_length=100)
    street = models.CharField(max_length=255)
    bank = models.ForeignKey(
        Bank,
        on_delete=models.PROTECT,
        related_name="%(class)s_set",
    )

    class Meta:
        abstract = True

    def __str__(self):
        return f"{self.first_name} {self.last_name}"


class Employee(Person):
    salary = models.DecimalField(max_digits=12, decimal_places=2)
    employee_number = models.PositiveIntegerField(unique=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="employee_profile")


class Customer(Person):
    salary = models.DecimalField(max_digits=12, decimal_places=2)
    customer_number = models.PositiveIntegerField(unique=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="customer_profile")
    is_deleted = models.BooleanField(default=False)

    def getAllAccounts(self) -> CustomerAccounts:
        from account.dto import CustomerAccounts
        from account.models import CheckingAccount, CustodyAccount, SavingsAccount

        return CustomerAccounts(
            checking_accounts=list(
                CheckingAccount.objects.filter(customerNumber=self.customer_number, isDeleted=False)
            ),
            savings_accounts=list(
                SavingsAccount.objects.filter(customerNumber=self.customer_number, isDeleted=False)
            ),
            custody_accounts=list(
                CustodyAccount.objects.filter(customerNumber=self.customer_number, isDeleted=False)
            ),
        )
    
    def openAccoount(self, accountType : str) -> bool:
        ...


class BankCard(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="cards")
    pin_hash = models.CharField(max_length=128, blank=True)
    failed_pin_attempts = models.PositiveSmallIntegerField(default=0)
    is_locked = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def set_pin(self, pin: str) -> None:
        from django.contrib.auth.hashers import make_password
        if self.is_locked:
            raise ValueError("A locked card must be reset by staff before its PIN can change.")
        if len(pin) != 4 or not pin.isdigit():
            raise ValueError("PIN must be exactly four digits.")
        self.pin_hash = make_password(pin)
        self.failed_pin_attempts = 0

    def check_pin(self, pin: str) -> bool:
        from django.contrib.auth.hashers import check_password
        return bool(self.pin_hash) and check_password(pin, self.pin_hash)

    def reset_lock(self) -> None:
        self.failed_pin_attempts = 0
        self.is_locked = False

    def __str__(self):
        return f"Card for customer {self.customer.customer_number}"
