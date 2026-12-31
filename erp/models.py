from decimal import Decimal
from django.db import models
from django.db.models import UniqueConstraint, Sum, Q
from django.core.exceptions import ValidationError
import datetime
from django.utils import timezone
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

def get_indian_financial_year(date_obj):
    if not date_obj:
        return ""
    if date_obj.month >= 4:
        return f"{date_obj.year}-{date_obj.year + 1}"
    return f"{date_obj.year - 1}-{date_obj.year}"


# --- CORE MODELS ---

class Party(models.Model):
    PARTY_TYPES = [
        ('customer', 'Customer'), 
        ('vendor', 'Vendor'), 
        ('both', 'Customer & Vendor')
    ]
    
    STATE_CHOICES = [
        ('Gujarat', 'Gujarat'), 
        ('Maharashtra', 'Maharashtra'), 
        ('Delhi', 'Delhi'),
        ('Rajasthan', 'Rajasthan'),
        ('Madhya Pradesh', 'Madhya Pradesh'),
        ('Haryana', 'Haryana'),
    ]

    name = models.CharField(max_length=100)
    party_type = models.CharField(max_length=10, choices=PARTY_TYPES)
    address = models.TextField()
    gstin = models.CharField(max_length=15, unique=True)
    phone = models.CharField(max_length=15, blank=True)
    state = models.CharField(max_length=50, choices=STATE_CHOICES, default='Gujarat')

    def __str__(self):
        return f"{self.name} ({self.party_type})"

class Product(models.Model):
    name = models.CharField(max_length=100)
    unit = models.CharField(max_length=10, choices=[('KGS', 'Kilograms'), ('NOS', 'Numbers'), ('MTR', 'Meters')])
    current_stock = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=18.00)
    hsn_code = models.CharField(max_length=10, blank=True)

    def __str__(self):
        return f"{self.name} | Stock: {self.current_stock} {self.unit}"

class PartyUnit(models.Model):
    party = models.ForeignKey(Party, on_delete=models.CASCADE, related_name='units')
    unit_name = models.CharField(max_length=100, help_text="e.g., Unit 7, Unit 4, UH10")
    address = models.TextField()
    state = models.CharField(
        max_length=50,
        choices=Party.STATE_CHOICES,
        blank=True,
        help_text="Leave blank to use main Party state"
    )

    class Meta:
        unique_together = ('party', 'unit_name')
        verbose_name = "Party Unit / Branch"
        verbose_name_plural = "Party Units / Branches"

    @property
    def effective_state(self):
        return self.state or self.party.state

    def __str__(self):
        return f"{self.party.name} - {self.unit_name}"


# --- PURCHASE ORDER & JOBWORK STOCK MODELS ---

class PurchaseOrder(models.Model):
    PO_TYPES = [
        ('jobwork', 'Jobwork'),
        ('sale', 'Sale'),
    ]

    po_number = models.CharField(max_length=50, unique=True, verbose_name="PO No.")
    po_type = models.CharField(max_length=10, choices=PO_TYPES, default='jobwork', verbose_name="PO Type")
    date = models.DateField(default=timezone.now, verbose_name="PO Date")
    customer = models.ForeignKey(Party, on_delete=models.CASCADE, related_name='purchase_orders')
    party_unit = models.ForeignKey(PartyUnit, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Customer Unit")

    # Jobwork billing details stored directly on the PO
    jobwork_item_type = models.CharField(
        max_length=150, blank=True, verbose_name="Incoming Material / Item Type",
        help_text="e.g., Bag Scrap Without Liner_N, PP Sheet_N"
    )
    jobwork_description = models.CharField(
        max_length=255, blank=True, verbose_name="Jobwork Invoice Description",
        help_text="e.g., REPROCESS GRANULES (LAM) (Jobwork)"
    )
    jobwork_sac_code = models.CharField(max_length=15, blank=True, default='998852', verbose_name="SAC Code")
    jobwork_rate = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Jobwork Rate")
    jobwork_gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=18.00, verbose_name="Jobwork GST %")
    uom = models.CharField(max_length=10, default='KGS', verbose_name="UOM")

    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['date', 'id']

    @property
    def total_received_or_ordered(self):
        if self.po_type == 'jobwork':
            return self.receipts.aggregate(total=Sum('received_qty'))['total'] or Decimal('0.00')
        return self.po_items.aggregate(total=Sum('ordered_qty'))['total'] or Decimal('0.00')

    @property
    def total_dispatched_qty(self):
        # Includes Processed/Sale Qty + Waste + Process Loss from all linked challans
        return ChallanItem.objects.filter(
            challan__purchase_order=self
        ).aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')

    @property
    def pending_qty(self):
        return self.total_received_or_ordered - self.total_dispatched_qty

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.po_type == 'jobwork' and self.jobwork_description:
            desc = self.jobwork_description.strip()[:100]
            if not Product.objects.filter(name__iexact=desc).exists():
                uom_upper = (self.uom or 'KGS').upper()
                unit_val = 'KGS' if uom_upper in ('KG', 'KGS') else (uom_upper if uom_upper in ('NOS', 'MTR') else 'KGS')
                Product.objects.create(
                    name=desc,
                    unit=unit_val,
                    gst_rate=self.jobwork_gst_rate or Decimal('18.00'),
                    hsn_code=(self.jobwork_sac_code or '998852')[:10],
                )

    def __str__(self):
        unit_label = f" ({self.party_unit.unit_name})" if self.party_unit else ""
        if self.pk:
            return f"PO {self.po_number} | {self.customer.name}{unit_label} [{self.get_po_type_display()}] | Pending: {self.pending_qty} {self.uom}"
        return f"PO {self.po_number} | {self.customer.name}{unit_label} [{self.get_po_type_display()}]"


class JobworkReceipt(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='receipts')
    receipt_date = models.DateField(default=timezone.now, verbose_name="Challan / Receipt Date")
    incoming_challan_number = models.CharField(max_length=50, blank=True, verbose_name="Customer Challan No.")
    work_order_number = models.CharField(max_length=50, blank=True, verbose_name="Work Order No.")
    item_type = models.CharField(max_length=150, blank=True, verbose_name="Item Type", help_text="Leave blank to use PO Item Type")
    output_description = models.CharField(
        max_length=255, blank=True, verbose_name="Output / Invoice Description",
        help_text="e.g., REPROCESS POLYPROPYLENE FOR FLEX SHEET (Leave blank to use PO default)"
    )
    sac_code = models.CharField(max_length=15, blank=True, verbose_name="SAC / HSN", help_text="Leave blank to use PO default")
    rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Jobwork Rate", help_text="Leave blank to use PO default")
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="GST %", help_text="Leave blank to use PO default")
    received_qty = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Received Qty (Op. Balance)")
    uom = models.CharField(max_length=10, default='KGS')
    remarks = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ['receipt_date', 'id']

    @property
    def effective_output_description(self):
        return (self.output_description or self.purchase_order.jobwork_description or '').strip()

    @property
    def effective_sac_code(self):
        return (self.sac_code or self.purchase_order.jobwork_sac_code or '998852').strip()

    @property
    def effective_rate(self):
        if self.rate is not None:
            return self.rate
        return self.purchase_order.jobwork_rate or Decimal('0.00')

    @property
    def effective_gst_rate(self):
        if self.gst_rate is not None:
            return self.gst_rate
        return self.purchase_order.jobwork_gst_rate or Decimal('18.00')

    def save(self, *args, **kwargs):
        if self.purchase_order_id:
            if not self.pk:
                self.receipt_date = self.purchase_order.date
            if not self.item_type and self.purchase_order.jobwork_item_type:
                self.item_type = self.purchase_order.jobwork_item_type
            if not self.output_description and self.purchase_order.jobwork_description:
                self.output_description = self.purchase_order.jobwork_description
            if not self.sac_code and self.purchase_order.jobwork_sac_code:
                self.sac_code = self.purchase_order.jobwork_sac_code
            if self.rate is None and self.purchase_order.jobwork_rate:
                self.rate = self.purchase_order.jobwork_rate
            if self.gst_rate is None and self.purchase_order.jobwork_gst_rate:
                self.gst_rate = self.purchase_order.jobwork_gst_rate
            if self.purchase_order.uom:
                self.uom = self.purchase_order.uom
        super().save(*args, **kwargs)

        desc = (self.output_description or '').strip()[:100]
        if desc and not Product.objects.filter(name__iexact=desc).exists():
            uom_upper = (self.uom or 'KGS').upper()
            unit_val = 'KGS' if uom_upper in ('KG', 'KGS') else (uom_upper if uom_upper in ('NOS', 'MTR') else 'KGS')
            Product.objects.create(
                name=desc,
                unit=unit_val,
                gst_rate=self.effective_gst_rate,
                hsn_code=self.effective_sac_code[:10],
            )

    def __str__(self):
        return f"PO {self.purchase_order.po_number} | {self.receipt_date} | {self.received_qty} {self.uom}"


class POItem(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='po_items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    description = models.CharField(max_length=255, blank=True, help_text="Optional custom description")
    hsn_code = models.CharField(max_length=15, blank=True, verbose_name="HSN/SAC")
    ordered_qty = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Ordered Qty")
    unit = models.CharField(max_length=10, blank=True)
    rate = models.DecimalField(max_digits=10, decimal_places=2)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="GST %")

    def save(self, *args, **kwargs):
        if not self.description:
            self.description = self.product.name
        if not self.hsn_code:
            self.hsn_code = self.product.hsn_code
        if not self.unit:
            self.unit = self.product.unit
        if self.gst_rate is None:
            self.gst_rate = self.product.gst_rate
        super().save(*args, **kwargs)

    @property
    def dispatched_qty(self):
        return ChallanItem.objects.filter(
            challan__purchase_order=self.purchase_order,
            product=self.product,
            item_type='billable'
        ).aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')

    @property
    def pending_qty(self):
        return self.ordered_qty - self.dispatched_qty

    def __str__(self):
        return f"{self.product.name} ({self.ordered_qty} {self.unit} @ {self.rate})"

# --- INVOICE MODELS ---

class Invoice(models.Model):
    invoice_number = models.CharField(max_length=20)
    date = models.DateField(default=timezone.now)
    financial_year = models.CharField(max_length=9, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    customer = models.ForeignKey(Party, on_delete=models.CASCADE)
    party_unit = models.ForeignKey(PartyUnit, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Customer Unit")
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='invoices', verbose_name="Linked PO")
    delivery_challan = models.ForeignKey('DeliveryChallan', on_delete=models.SET_NULL, null=True, blank=True, related_name='invoices', verbose_name="Linked Challan")

    po_number = models.CharField(max_length=50, blank=True, verbose_name="PO Number")
    vehicle_number = models.CharField(max_length=20, blank=True, verbose_name="Vehicle Number")

    # --- SHIPPING FIELDS ---
    shipping_name = models.CharField(max_length=100, blank=True, verbose_name="Ship To Name")
    shipping_address = models.TextField(blank=True, verbose_name="Ship To Address")
    shipping_state = models.CharField(max_length=50, choices=Party.STATE_CHOICES, blank=True, verbose_name="Ship To State")
    shipping_gstin = models.CharField(max_length=15, blank=True, verbose_name="Ship To GSTIN")

    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    grand_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=['invoice_number', 'financial_year'],
                name='unique_invoice_per_fy'
            )
        ]

    def clean(self):
        temp_fy = get_indian_financial_year(self.date)
        if Invoice.objects.filter(
            invoice_number=self.invoice_number,
            financial_year=temp_fy
        ).exclude(pk=self.pk).exists():
            raise ValidationError(
                f"Invoice number '{self.invoice_number}' already exists in financial year {temp_fy}."
            )

    def save(self, *args, **kwargs):
        self.financial_year = get_indian_financial_year(self.date)
        if self.purchase_order and not self.po_number:
            self.po_number = self.purchase_order.po_number
        
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.invoice_number} - {self.customer.name}"


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    description = models.CharField(max_length=255, blank=True, verbose_name="Description")
    hsn_sac = models.CharField(max_length=15, blank=True, verbose_name="HSN/SAC")
    unit = models.CharField(max_length=10, blank=True, default='KGS')
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="GST %")

    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    rate = models.DecimalField(max_digits=10, decimal_places=2)
    amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False)
    cgst = models.DecimalField(max_digits=10, decimal_places=2, default=0, editable=False)
    sgst = models.DecimalField(max_digits=10, decimal_places=2, default=0, editable=False)
    igst = models.DecimalField(max_digits=10, decimal_places=2, default=0, editable=False)

    def save(self, *args, **kwargs):
        if self.product:
            if not self.description:
                self.description = self.product.name
                self.unit = self.product.unit
            if not self.hsn_sac:
                self.hsn_sac = self.product.hsn_code
            if not self.unit:
                self.unit = self.product.unit
            if self.gst_rate is None:
                self.gst_rate = self.product.gst_rate

        if self.gst_rate is None:
            self.gst_rate = Decimal('18.00')

        self.amount = self.quantity * self.rate
        tax_amount = (self.amount * self.gst_rate) / Decimal('100')

        if self.invoice.customer.state == 'Gujarat':
            self.cgst = tax_amount / 2
            self.sgst = tax_amount / 2
            self.igst = 0
        else:
            self.cgst = 0
            self.sgst = 0
            self.igst = tax_amount

        super().save(*args, **kwargs)

# --- FACTORY / PRODUCTION MODELS ---

class Production(models.Model):
    date = models.DateField(default=timezone.now)
    finished_good = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='produced_in', verbose_name="Finished Good Produced")
    output_qty = models.DecimalField(max_digits=10, decimal_places=2, help_text="Qty Produced (KGS)")
    waste_qty = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Waste Generated (KGS)")
    
    def __str__(self):
        return f"PROD-{self.id} | {self.date} | {self.finished_good.name}"

class ProductionInput(models.Model):
    production = models.ForeignKey(Production, on_delete=models.CASCADE, related_name='inputs')
    raw_material = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='consumed_in')
    quantity = models.DecimalField(max_digits=10, decimal_places=2, help_text="Qty Used (KGS)")

    def __str__(self):
        return f"{self.raw_material.name} - {self.quantity}"

# --- SIGNALS (THE RELIABLE STOCK LOGIC) ---

@receiver(post_save, sender=Production)
def add_fg_stock(sender, instance, created, **kwargs):
    if created:
        instance.finished_good.current_stock += instance.output_qty
        instance.finished_good.save()

@receiver(post_delete, sender=Production)
def remove_fg_stock(sender, instance, **kwargs):
    instance.finished_good.current_stock -= instance.output_qty
    instance.finished_good.save()

@receiver(post_save, sender=ProductionInput)
def remove_rm_stock(sender, instance, created, **kwargs):
    if created:
        instance.raw_material.current_stock -= instance.quantity
        instance.raw_material.save()

@receiver(post_delete, sender=ProductionInput)
def restore_rm_stock(sender, instance, **kwargs):
    instance.raw_material.current_stock += instance.quantity
    instance.raw_material.save()

# --- NEW MODELS ---

class DeliveryChallan(models.Model):
    challan_number = models.CharField(max_length=20)
    date = models.DateField(default=timezone.now)
    financial_year = models.CharField(max_length=9, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    customer = models.ForeignKey(Party, on_delete=models.CASCADE)
    party_unit = models.ForeignKey(PartyUnit, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Customer Unit")
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='challans', verbose_name="Linked PO")

    po_number = models.CharField(max_length=50, blank=True, verbose_name="Order No / PO")
    vehicle_number = models.CharField(max_length=20, blank=True)
    job_work_nature = models.TextField(blank=True, verbose_name="Nature of Processing")

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=['challan_number', 'financial_year'],
                name='unique_challan_per_fy'
            )
        ]

    def clean(self):
        temp_fy = get_indian_financial_year(self.date)
        if DeliveryChallan.objects.filter(
            challan_number=self.challan_number,
            financial_year=temp_fy
        ).exclude(pk=self.pk).exists():
            raise ValidationError(
                f"Challan number '{self.challan_number}' already exists in financial year {temp_fy}."
            )

    def save(self, *args, **kwargs):
        self.financial_year = get_indian_financial_year(self.date)
        if self.purchase_order:
            if not self.po_number:
                self.po_number = self.purchase_order.po_number
            if not self.party_unit and self.purchase_order.party_unit:
                self.party_unit = self.purchase_order.party_unit
        super().save(*args, **kwargs)

    @property
    def total_qty(self):
        return self.items.aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')

    @property
    def billable_qty(self):
        return self.items.filter(item_type='billable').aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')

    def __str__(self):
        return f"DC-{self.challan_number} ({self.financial_year})"


class ChallanItem(models.Model):
    ITEM_TYPES = [
        ('billable', 'Processed / Sale Goods (Billable)'),
        ('deduction', 'Waste / Process Loss (Non-Billable)'),
    ]

    challan = models.ForeignKey(DeliveryChallan, on_delete=models.CASCADE, related_name='items')
    item_type = models.CharField(max_length=15, choices=ITEM_TYPES, default='billable', verbose_name="Row Type")
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    description = models.TextField(blank=True, verbose_name="Particulars")
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    remarks = models.CharField(max_length=100, blank=True)

class PaymentReceived(models.Model):
    date = models.DateField(default=timezone.now)
    party = models.ForeignKey(Party, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    mode = models.CharField(max_length=50, default='Bank Transfer')
    reference_number = models.CharField(max_length=50, blank=True)
    remarks = models.TextField(blank=True)
    
class PurchaseInvoice(models.Model):
    date = models.DateField(default=timezone.now)
    financial_year = models.CharField(max_length=9, blank=True, editable=False)
    vendor = models.ForeignKey(Party, on_delete=models.CASCADE, verbose_name="Bill From")
    party_unit = models.ForeignKey(PartyUnit, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Vendor Unit")
    invoice_number = models.CharField(max_length=50, blank=True, verbose_name="Vendor Bill No.")
    tcs_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="TCS %", help_text="e.g., 1 for 1% TCS on scrap")

    taxable_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gst_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tcs_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    grand_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    remarks = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']
        constraints = [
            UniqueConstraint(
                fields=['vendor', 'invoice_number', 'financial_year'],
                condition=~Q(invoice_number=''),
                name='unique_purchase_invoice_per_vendor_fy'
            )
        ]

    def clean(self):
        if self.invoice_number:
            self.invoice_number = self.invoice_number.strip()
        if self.invoice_number and self.vendor_id:
            temp_fy = get_indian_financial_year(self.date)
            if PurchaseInvoice.objects.filter(
                vendor=self.vendor,
                invoice_number__iexact=self.invoice_number,
                financial_year=temp_fy
            ).exclude(pk=self.pk).exists():
                raise ValidationError({
                    'invoice_number': f"Bill No. '{self.invoice_number}' for {self.vendor.name} already exists in financial year {temp_fy}."
                })

    def save(self, *args, **kwargs):
        if self.invoice_number:
            self.invoice_number = self.invoice_number.strip()
        self.financial_year = get_indian_financial_year(self.date)
        super().save(*args, **kwargs)

    def recalculate_totals(self):
        items = self.items.all()
        taxable = sum((i.amount for i in items), Decimal('0.00'))
        cgst = sum((i.cgst for i in items), Decimal('0.00'))
        sgst = sum((i.sgst for i in items), Decimal('0.00'))
        igst = sum((i.igst for i in items), Decimal('0.00'))
        gst = cgst + sgst + igst
        with_gst = taxable + gst
        tcs = (with_gst * (self.tcs_rate or Decimal('0.00'))) / Decimal('100')
        grand = with_gst + tcs

        PurchaseInvoice.objects.filter(pk=self.pk).update(
            taxable_total=taxable,
            cgst_total=cgst,
            sgst_total=sgst,
            igst_total=igst,
            gst_total=gst,
            tcs_amount=tcs,
            grand_total=grand,
        )

    def __str__(self):
        bill_ref = f" #{self.invoice_number}" if self.invoice_number else ""
        return f"{self.date.strftime('%d-%b-%y')} - {self.vendor.name}{bill_ref}"


class PurchaseItem(models.Model):
    purchase_invoice = models.ForeignKey(PurchaseInvoice, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, help_text="Optional — leave blank for one-off bills")
    description = models.CharField(max_length=255, blank=True, verbose_name="Description of Product")
    hsn_code = models.CharField(max_length=15, blank=True, verbose_name="HSN/SAC")
    quantity = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Qty")
    rate = models.DecimalField(max_digits=10, decimal_places=2)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="GST %", help_text="18, 12, 5, or 0")

    amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)
    cgst = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)
    sgst = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)
    igst = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)

    def save(self, *args, **kwargs):
        if self.product:
            if not self.description:
                self.description = self.product.name
            if not self.hsn_code:
                self.hsn_code = self.product.hsn_code
            if self.gst_rate is None:
                self.gst_rate = self.product.gst_rate

        if self.gst_rate is None:
            self.gst_rate = Decimal('18.00')

        self.amount = self.quantity * self.rate
        tax_amount = (self.amount * self.gst_rate) / Decimal('100')

        vendor_state = (
            self.purchase_invoice.party_unit.effective_state
            if self.purchase_invoice.party_unit
            else self.purchase_invoice.vendor.state
        )
        if vendor_state == 'Gujarat':
            self.cgst = tax_amount / 2
            self.sgst = tax_amount / 2
            self.igst = Decimal('0.00')
        else:
            self.cgst = Decimal('0.00')
            self.sgst = Decimal('0.00')
            self.igst = tax_amount

        super().save(*args, **kwargs)

