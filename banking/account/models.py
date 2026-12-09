from django.db import models
from decimal import Decimal
from django.core.exceptions import ValidationError

# Create your models here.
class Account(models.Model):
    id = models.BigAutoField(primary_key=True)
    iban = models.CharField(max_length=34)
    accountNumber = models.CharField(max_length=34)
    label = models.CharField(max_length=255)
    creationDate = models.DateField()
    customerNumber = models.IntegerField()
    isDeleted = models.BooleanField(default=False)

    # no Account table is created
    # abstract fields are added to individual child tables
    class Meta:
        abstract = True

class CheckingAccount(Account):
    balance = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    overdraftLimit = models.DecimalField(max_digits=15, decimal_places=2)

    def getAvailableFunds(self) -> Decimal:
        return self.balance + self.overdraftLimit

    def canDebit(self, amount : Decimal) -> bool:
        return amount > 0 and self.balance - amount >= -self.overdraftLimit

    def debit(self, amount : Decimal) -> None:
        if not self.canDebit(amount):
            raise ValidationError("Insufficient available funds.")
        self.balance -= amount

    def credit(self, amount : Decimal) -> None:
        if amount <= 0:
            raise ValidationError("Amount must be positive.")
        self.balance += amount

class SavingsAccount(Account):
    balance = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    refCheckAcc = models.ForeignKey(
        "CheckingAccount",
        on_delete=models.PROTECT,
        related_name="savings_accounts"
    )

    def canDebit(self, amount : Decimal) -> bool:
        return amount > 0 and self.balance >= amount

    def getRefAccount(self) -> CheckingAccount:
        return self.refCheckAcc

    def debit(self, amount : Decimal) -> None:
        if not self.canDebit(amount):
            raise ValidationError("Insufficient available funds.")
        self.balance -= amount
    
    def credit(self, amount : Decimal) -> None:
        if amount <= 0:
            raise ValidationError("Amount must be positive.")
        self.balance += amount

class CustodyAccount(Account):
    refCheckAcc = models.ForeignKey(
        "CheckingAccount",
        on_delete=models.PROTECT,
        related_name="custody_accounts",
    )
    '''
    stocks = models.ManyToManyField(
        Stock,
        through="Holding",
        related_name="custody_accounts",
        blank=True,
    )
    '''

    def addPurchase(self, *, stock, quantity: int, purchase_price: Decimal, purchase_date):
        """Create a purchase lot (diagram-aligned helper, additive)."""

        if not isinstance(quantity, int) or quantity <= 0:
            raise ValidationError("Quantity must be a whole number greater than zero.")
        if not purchase_price.is_finite() or purchase_price <= 0:
            raise ValidationError("A stock price must be a positive number.")
        return PurchasedStock.objects.create(
            custody_account=self,
            stock=stock,
            purchase_date=purchase_date,
            purchase_price=purchase_price,
            purchase_quantity=quantity,
            remaining_quantity=quantity,
        )

    def getHoldings(self):
        """Return this account's still-held lots in FIFO order."""

        return self.purchased_stocks.filter(
            remaining_quantity__gt=0
        ).select_related("stock").order_by("purchase_date", "id")

    def getQuantity(self, isin: str) -> int:
        """Return the removable quantity of one ISIN across all lots."""

        isin = (isin or "").strip().upper()
        if not isin:
            return 0
        return sum(
            self.purchased_stocks.filter(
                stock__isin=isin,
                remaining_quantity__gt=0,
            ).values_list("remaining_quantity", flat=True)
        )

    def canSell(self, isin: str, quantity: int) -> bool:
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            return False
        return self.getQuantity(isin) >= quantity

class PurchasedStock(models.Model):
    id = models.BigAutoField(primary_key=True)
    custody_account = models.ForeignKey(
        CustodyAccount,
        on_delete=models.CASCADE,
        related_name="purchased_stocks",
    )
    stock = models.ForeignKey(
        "stockMarket.Stock",
        on_delete=models.PROTECT,
        related_name="purchase_lots",
    )

    purchase_date = models.DateTimeField()
    purchase_price = models.DecimalField(max_digits=15, decimal_places=4)
    purchase_quantity = models.PositiveIntegerField()
    remaining_quantity = models.PositiveIntegerField()

    def getRemainingCost(self) -> Decimal:
        return self.purchase_price * self.remaining_quantity

    def getMarketValue(self) -> Decimal:
        return self.stock.price * self.remaining_quantity

    def reduceQuantity(self, quantity: int) -> None:
        if not isinstance(quantity, int) or quantity <= 0:
            raise ValidationError("Quantity must be a whole number greater than zero.")
        if quantity > self.remaining_quantity:
            raise ValidationError("Quantity exceeds the remaining holding.")
        self.remaining_quantity -= quantity

    def increaseQuantity(self, quantity: int) -> None:
        if not isinstance(quantity, int) or quantity <= 0:
            raise ValidationError("Quantity must be a whole number greater than zero.")
        if self.remaining_quantity + quantity > self.purchase_quantity:
            raise ValidationError("Quantity exceeds the original purchase quantity.")
        self.remaining_quantity += quantity
