from decimal import Decimal
from django.db.models import Sum
from django.utils import timezone
from .models import (
    Product, Party, PartyUnit, PurchaseOrder, JobworkReceipt, POItem,
    Invoice, InvoiceItem, Production, ProductionInput,
    DeliveryChallan, ChallanItem, PaymentReceived,
    PurchaseInvoice, PurchaseItem
)
from django.core.exceptions import ValidationError
import openpyxl
from django.http import HttpResponse
from datetime import datetime
from import_export.admin import ImportExportModelAdmin
from django.contrib import admin
from django import forms
from django.db import models
from django.utils.html import format_html
from django.urls import reverse
from django.shortcuts import redirect
from django.http import HttpResponseRedirect
from django.contrib import messages
import openpyxl
from openpyxl.styles import Font, Alignment

class MonthYearFilter(admin.SimpleListFilter):
    title = 'Month / Year'
    parameter_name = 'month_year'

    def lookups(self, request, model_admin):
        dates = model_admin.model.objects.dates('date', 'month', order='DESC')
        return [(d.strftime('%Y-%m'), d.strftime('%b %Y')) for d in dates]

    def queryset(self, request, queryset):
        if self.value():
            try:
                year, month = map(int, self.value().split('-'))
                return queryset.filter(date__year=year, date__month=month)
            except (ValueError, TypeError):
                return queryset
        return queryset

# --- Product & Party Admins ---
@admin.register(Product)
class ProductAdmin(ImportExportModelAdmin):
    list_display = ('name', 'current_stock', 'unit', 'gst_rate')
    search_fields = ('name', 'hsn_code')

class PartyUnitInline(admin.TabularInline):
    model = PartyUnit
    extra = 1

@admin.register(Party)
class PartyAdmin(ImportExportModelAdmin):
    list_display = ('name', 'party_type', 'gstin', 'phone', 'state')
    search_fields = ('name', 'gstin')
    list_filter = ('party_type', 'state')
    inlines = [PartyUnitInline]

# --- PURCHASE ORDER & STOCK TRACKING ---

def export_pending_po_stock(modeladmin, request, queryset):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pending PO Stock"

    ws.append(['PO / Jobwork Stock Details'])
    headers = [
        'Sr. No.', 'Customer / Unit', 'PO Type', 'Item Type', 'UOM',
        'Op. Balance', 'PO No.', 'Challan / PO Date', 'Dispatch Qty',
        'Closing Stock', 'Bill/Challan no. & Bill date', 'Balance Qty'
    ]
    ws.append(headers)

    def build_ref_str(challans):
        refs = []
        for ch in challans:
            inv = ch.invoices.first()
            if inv:
                refs.append(f"{inv.invoice_number}/CH{ch.challan_number} ({inv.date.strftime('%d/%m/%y')})")
            else:
                refs.append(f"CH{ch.challan_number} ({ch.date.strftime('%d/%m/%y')})")
        return ", ".join(refs) if refs else "-"

    running_balance = 0.0
    sr_no = 0

    for po in queryset.order_by('date', 'id'):
        unit_str = f"{po.customer.name} ({po.party_unit.unit_name})" if po.party_unit else po.customer.name
        po_challans = list(po.challans.all().order_by('date', 'id'))
        rows_to_write = []

        if po.po_type == 'jobwork':
            receipts = list(po.receipts.all())
            if receipts:
                # Group receipts by item type so each distinct material gets its own row
                grouped = {}
                for r in receipts:
                    label = (r.item_type or r.output_description or po.jobwork_item_type or po.jobwork_description or '-').strip()
                    key = label.lower()
                    if key not in grouped:
                        grouped[key] = {
                            'label': label,
                            'uom': r.uom or po.uom,
                            'date': r.receipt_date or po.date,
                            'op_balance': 0.0,
                            'match_names': set(),
                        }
                    grouped[key]['op_balance'] += float(r.received_qty or 0)
                    if r.item_type:
                        grouped[key]['match_names'].add(r.item_type.strip().lower())
                    if r.output_description:
                        grouped[key]['match_names'].add(r.output_description.strip().lower())

                is_multi_item = len(grouped) > 1
                for g in grouped.values():
                    if not is_multi_item:
                        dispatch_qty = float(po.total_dispatched_qty)
                        matched_challans = po_challans
                    else:
                        dispatch_qty = 0.0
                        matched_challans = []
                        for ch in po_challans:
                            billable = list(ch.items.filter(item_type='billable'))
                            matched_items = [
                                item for item in billable
                                if (item.product and item.product.name.strip().lower() in g['match_names'])
                                or (item.description and item.description.strip().lower() in g['match_names'])
                            ]
                            if matched_items:
                                matched_challans.append(ch)
                                if len(matched_items) == len(billable):
                                    # Whole challan (including waste/process loss) belongs to this item
                                    dispatch_qty += float(ch.total_qty)
                                else:
                                    dispatch_qty += sum(float(i.quantity) for i in matched_items)

                    rows_to_write.append((
                        g['label'], g['uom'], g['op_balance'], g['date'],
                        dispatch_qty, build_ref_str(matched_challans)
                    ))
            else:
                item_label = po.jobwork_item_type or po.jobwork_description or '-'
                rows_to_write.append((
                    item_label, po.uom, float(po.total_received_or_ordered), po.date,
                    float(po.total_dispatched_qty), build_ref_str(po_challans)
                ))
        else:
            po_items = list(po.po_items.all())
            if po_items:
                for pi in po_items:
                    matched_challans = [
                        ch for ch in po_challans
                        if ch.items.filter(product=pi.product, item_type='billable').exists()
                    ]
                    rows_to_write.append((
                        pi.description or pi.product.name,
                        pi.unit or po.uom,
                        float(pi.ordered_qty),
                        po.date,
                        float(pi.dispatched_qty),
                        build_ref_str(matched_challans)
                    ))
            else:
                rows_to_write.append((
                    '-', po.uom, float(po.total_received_or_ordered), po.date,
                    float(po.total_dispatched_qty), build_ref_str(po_challans)
                ))

        for item_label, uom, op_balance, row_date, dispatch_qty, ref_str in rows_to_write:
            sr_no += 1
            closing_stock = op_balance - dispatch_qty
            running_balance += closing_stock
            ws.append([
                sr_no,
                unit_str,
                po.get_po_type_display(),
                item_label,
                uom,
                op_balance,
                po.po_number,
                row_date.strftime('%d-%b-%y') if row_date else '',
                dispatch_qty,
                closing_stock,
                ref_str,
                running_balance,
            ])

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename=Pending_PO_Stock_{datetime.now().strftime("%Y-%m-%d")}.xlsx'
    wb.save(response)
    return response

export_pending_po_stock.short_description = "Export Pending PO Stock (Excel)"


class JobworkReceiptInline(admin.StackedInline):
    model = JobworkReceipt
    extra = 1
    fields = (
        'incoming_challan_number',
        'work_order_number',
        'item_type',
        'output_description',
        'received_qty',
        'sac_code',
        'rate',
        'gst_rate',
        'remarks',
    )

class POItemInline(admin.TabularInline):
    model = POItem
    extra = 1
    fields = ('product', 'description', 'hsn_code', 'ordered_qty', 'unit', 'rate', 'gst_rate', 'dispatched_qty', 'pending_qty')
    readonly_fields = ('dispatched_qty', 'pending_qty')


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(ImportExportModelAdmin):
    list_display = (
        'po_number', 'po_type', 'formatted_date', 'customer_unit_display',
        'item_display', 'received_qty_display', 'dispatched_qty_display',
        'pending_qty_display', 'refs_display'
    )
    list_filter = ('po_type', MonthYearFilter, 'customer', 'party_unit', 'date')
    search_fields = ('po_number', 'customer__name', 'jobwork_item_type', 'jobwork_description')
    actions = [export_pending_po_stock]
    inlines = [JobworkReceiptInline, POItemInline]
    autocomplete_fields = ['customer']
    ordering = ('-date', '-id')
    class Media:
        js = ('admin/js/po_type_toggle.js',)

    def get_fieldsets(self, request, obj=None):
        fieldsets = [
            ('PO Details', {
                'fields': ('po_number', 'po_type', 'date', 'customer', 'party_unit', 'uom', 'remarks')
            }),
        ]
        if obj and (obj.jobwork_item_type or obj.jobwork_description or obj.jobwork_rate):
            fieldsets.append(('Jobwork Billing Details (Legacy)', {
                'fields': ('jobwork_item_type', 'jobwork_description', 'jobwork_sac_code', 'jobwork_rate', 'jobwork_gst_rate'),
                'classes': ('jobwork-only-fieldset', 'collapse'),
            }))
        if obj:
            fieldsets.append(('Stock Summary', {
                'fields': ('received_qty_display', 'dispatched_qty_display', 'pending_qty_display')
            }))
        return fieldsets

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ('received_qty_display', 'dispatched_qty_display', 'pending_qty_display')
        return ()

    def formatted_date(self, obj):
        return format_html('<span style="white-space: nowrap;">{}</span>', obj.date.strftime('%d-%b-%y'))
    formatted_date.short_description = "Date"
    formatted_date.admin_order_field = 'date'

    def customer_unit_display(self, obj):
        if obj.party_unit:
            return f"{obj.customer.name} ({obj.party_unit.unit_name})"
        return obj.customer.name
    customer_unit_display.short_description = "Customer / Unit"

    def item_display(self, obj):
        if obj.po_type == 'jobwork':
            items = list(dict.fromkeys(
                r.item_type or r.output_description
                for r in obj.receipts.all()
                if r.item_type or r.output_description
            ))
            if items:
                return ", ".join(items)
            return obj.jobwork_item_type or obj.jobwork_description or "-"
        return ", ".join(obj.po_items.values_list('description', flat=True)) or "-"
    item_display.short_description = "Item"

    def received_qty_display(self, obj):
        return f"{obj.total_received_or_ordered} {obj.uom}"
    received_qty_display.short_description = "Op. Bal / Ordered"

    def dispatched_qty_display(self, obj):
        return f"{obj.total_dispatched_qty} {obj.uom}"
    dispatched_qty_display.short_description = "Dispatched"

    def pending_qty_display(self, obj):
        color = "#d9534f" if obj.pending_qty > 0 else "#28a745"
        return format_html('<strong style="color:{}; white-space:nowrap;">{} {}</strong>', color, obj.pending_qty, obj.uom)
    pending_qty_display.short_description = "Pending Qty"

    def refs_display(self, obj):
        refs = []
        for ch in obj.challans.all().order_by('date', 'id'):
            inv = ch.invoices.first()
            if inv:
                refs.append(f"{inv.invoice_number}/CH{ch.challan_number}")
            else:
                refs.append(f"CH{ch.challan_number}")
        return ", ".join(refs) if refs else "-"
    refs_display.short_description = "Bill / Challan"

# --- Invoice Configuration ---

class InvoiceItemInline(admin.TabularInline):
    model = InvoiceItem
    extra = 1
    readonly_fields = ('amount', 'cgst', 'sgst', 'igst')
    autocomplete_fields = ['product']

    def get_fields(self, request, obj=None):
        if obj and (obj.purchase_order or obj.delivery_challan):
            return ('product', 'description', 'hsn_sac', 'unit', 'gst_rate', 'quantity', 'rate', 'amount', 'cgst', 'sgst', 'igst')
        return ('product', 'quantity', 'rate', 'amount', 'cgst', 'sgst', 'igst')

def export_invoices_detailed(modeladmin, request, queryset):
    # 1. Setup Excel
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Detailed Invoices"

    # 2. Write Headers
    headers = ['Date', 'Invoice No', 'Customer', 'GSTIN', 'Product', 'HSN', 'Qty', 'Unit', 'Rate', 'Amount', 'CGST', 'SGST', 'IGST', 'Total Line Item']
    ws.append(headers)

    # 3. Loop through selected Invoices
    for invoice in queryset:
        # Loop through every item inside the invoice
        for item in invoice.items.all():
            # Write a row for this specific item
            ws.append([
                invoice.date,                   # Date
                invoice.invoice_number,         # Invoice No
                invoice.customer.name,          # Customer
                invoice.customer.gstin,         # GSTIN
                item.description or (item.product.name if item.product else ''),  # Product / Description
                item.hsn_sac or (item.product.hsn_code if item.product else ''),  # HSN/SAC
                item.quantity,                                                    # Qty
                item.unit or (item.product.unit if item.product else ''),         # Unit
                item.rate,                      # Rate
                item.amount,                    # Taxable Value
                item.cgst,                      # CGST
                item.sgst,                      # SGST
                item.igst,                      # IGST
                item.amount + item.cgst + item.sgst + item.igst  # Total for this item
            ])

    # 4. Return file
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename=Sales_Register_{datetime.now().strftime("%Y-%m-%d")}.xlsx'
    wb.save(response)
    return response

export_invoices_detailed.short_description = "Export Detailed Report (Excel)"

def export_sale_report_format(modeladmin, request, queryset):
    wb = openpyxl.Workbook()

    font_regular = Font(name='Arial', size=10, bold=False)
    font_bold = Font(name='Arial', size=10, bold=True)
    align_left = Alignment(horizontal='left', vertical='bottom')
    align_right = Alignment(horizontal='right', vertical='bottom')
    align_general = Alignment(horizontal='general', vertical='bottom')

    invoices = queryset.select_related('customer').prefetch_related('items__product').order_by('date', 'id')

    # --- SHEET 1: Sale Report ---
    ws1 = wb.active
    ws1.title = "Sale Report"

    now = timezone.localtime()
    gen_str = f"Generated on {now.strftime('%b %d,%Y at %I:%M ')}{now.strftime('%p').lower()}"
    c = ws1.cell(row=1, column=1, value=gen_str)
    c.font = font_regular
    c.alignment = align_general

    # Row 3: UserName | All Users
    for col_idx, val in enumerate(['UserName', 'All Users'], start=1):
        cell = ws1.cell(row=3, column=col_idx, value=val)
        cell.font = font_bold
        cell.alignment = align_left

    # Row 4: Headers
    sale_headers = [
        'Date', 'Party Name', "Party's GSTIN No.", 'Invoice No.',
        'Transaction Type', 'Total Amount', 'Payment Type',
        'Received Amount', 'Balance Amount', 'Description',
        'Transport Name', 'Vehicle Number'
    ]
    for col_idx, header in enumerate(sale_headers, start=1):
        cell = ws1.cell(row=4, column=col_idx, value=header)
        cell.font = font_bold
        cell.alignment = align_left

    # Row 6+: Invoice rows (Row 5 left blank to match template)
    row_num = 6
    right_cols_s1 = {6, 8, 9}  # Total Amount, Received Amount, Balance Amount
    for inv in invoices:
        inv_no_val = int(inv.invoice_number) if str(inv.invoice_number).isdigit() else inv.invoice_number
        grand_str = f"{inv.grand_total:.2f}"
        row_values = [
            inv.date.strftime('%d/%m/%Y') if inv.date else '',
            inv.customer.name,
            inv.customer.gstin or ' ',
            inv_no_val,
            'Sale',
            grand_str,
            '',
            '0.00',
            grand_str,
            '',
            'PRIVATE VEHICLE' if inv.vehicle_number else '',
            (inv.vehicle_number or '').upper(),
        ]
        for col_idx, val in enumerate(row_values, start=1):
            cell = ws1.cell(row=row_num, column=col_idx, value=val)
            cell.font = font_regular
            cell.alignment = align_right if col_idx in right_cols_s1 else align_general
        row_num += 1

    for col_idx in range(1, len(sale_headers) + 1):
        ws1.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = 16

    # --- SHEET 2: Sale Items ---
    ws2 = wb.create_sheet(title="Sale Items")

    # Row 1: Username | All Users
    for col_idx, val in enumerate(['Username', 'All Users'], start=1):
        cell = ws2.cell(row=1, column=col_idx, value=val)
        cell.font = font_bold
        cell.alignment = align_left

    # Row 2: Headers
    item_headers = [
        'Date', 'Party Name', 'Invoice No.', 'Item Name', 'HSN/SAC',
        'Quantity', 'Unit', 'Price/Unit', 'GST', 'Amount',
        'SALES LEDGER', 'CGST', 'SGST', 'IGST'
    ]
    for col_idx, header in enumerate(item_headers, start=1):
        cell = ws2.cell(row=2, column=col_idx, value=header)
        cell.font = font_bold
        cell.alignment = align_left

    # Row 3+: Line items
    row_num = 3
    right_cols_s2 = {8, 9, 10, 12, 13, 14}  # Price/Unit, GST, Amount, CGST, SGST, IGST
    for inv in invoices:
        inv_no_val = int(inv.invoice_number) if str(inv.invoice_number).isdigit() else inv.invoice_number
        date_str = inv.date.strftime('%d/%m/%Y') if inv.date else ''

        for item in inv.items.all():
            item_name = item.description or (item.product.name if item.product else '')
            raw_hsn = (item.hsn_sac or (item.product.hsn_code if item.product else '')).strip()
            hsn_val = int(raw_hsn) if raw_hsn.isdigit() else raw_hsn
            unit_val = item.unit or (item.product.unit if item.product else '')

            item_gst = (item.cgst or Decimal('0.00')) + (item.sgst or Decimal('0.00')) + (item.igst or Decimal('0.00'))
            gst_pct = item.gst_rate if item.gst_rate is not None else (item.product.gst_rate if item.product else Decimal('0.00'))
            line_total = (item.amount or Decimal('0.00')) + item_gst

            row_values = [
                date_str,
                inv.customer.name,
                inv_no_val,
                item_name,
                hsn_val,
                f"{float(item.quantity):.1f}",
                unit_val,
                float(item.rate),
                f"{item_gst:.2f}({float(gst_pct):.1f}%)",
                f"{line_total:.2f}",
                ' ',
                f"{item.cgst:.2f}" if item.cgst else '',
                f"{item.sgst:.2f}" if item.sgst else '',
                f"{item.igst:.2f}" if item.igst else '',
            ]
            for col_idx, val in enumerate(row_values, start=1):
                cell = ws2.cell(row=row_num, column=col_idx, value=val)
                cell.font = font_regular
                cell.alignment = align_right if col_idx in right_cols_s2 else align_general
            row_num += 1

    s2_widths = [17, 25, 17, 17, 17, 9, 5, 10, 17, 17, 17, 17, 17, 17]
    for col_idx, width in enumerate(s2_widths, start=1):
        ws2.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width

    # Filename using selected date range
    dates = [d for d in invoices.values_list('date', flat=True) if d]
    if dates:
        start_str = min(dates).strftime('%d-%m-%Y')
        end_str = max(dates).strftime('%d-%m-%Y')
        filename = f"Sale_Report_{start_str}_to_{end_str}.xlsx"
    else:
        today_str = timezone.localdate().strftime('%d-%m-%Y')
        filename = f"Sale_Report_{today_str}_to_{today_str}.xlsx"

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response

export_sale_report_format.short_description = "Export Sale Report (2-Sheet Format)"

@admin.register(Invoice)
class InvoiceAdmin(ImportExportModelAdmin):
    change_list_template = "admin/erp/gst_changelist.html"
    list_display = ('inv_num_display', 'fy_display', 'formatted_date', 'customer', 'grand_total', 'pdf_button')
    search_fields = ('invoice_number', 'financial_year', 'customer__name', 'po_number')
    list_filter = ('financial_year', MonthYearFilter, 'date', 'customer')
    actions = [export_invoices_detailed, export_sale_report_format]
    inlines = [InvoiceItemInline]
    autocomplete_fields = ['customer', 'purchase_order']

    # --- 1. HIDE ZEROS LOGIC ---
    # REPLACE your old get_fieldsets with this new one:
    def get_fieldsets(self, request, obj=None):
        fieldsets = [
            ('Basic Info', {
                'fields': ('customer', 'party_unit', 'purchase_order', 'delivery_challan', 'invoice_number', 'date', 'po_number', 'vehicle_number')
            }),
            # NEW: Shipping Section with the checkbox description
            ('Shipping Details', {
                'fields': ('shipping_name', 'shipping_address', 'shipping_state', 'shipping_gstin'),
                'description': '<input type="checkbox" id="same_as_bill_to" style="margin-right:5px;"> <strong>Ship to same address as Customer?</strong> (Uncheck to edit)'
            }),
        ]
        # Logic to only show Totals when editing (hides zeros on new invoices)
        if obj:
            fieldsets.append(('Totals', {'fields': ('total_amount', 'cgst_total', 'sgst_total', 'igst_total', 'grand_total'), 'classes': ('collapse',)}))
        return fieldsets

    # ADD this at the bottom of the InvoiceAdmin class (indentation must match the def above)
    class Media:
        js = ('admin/js/invoice_shipping.js',)

    def get_readonly_fields(self, request, obj=None):
        return ('total_amount', 'cgst_total', 'sgst_total', 'igst_total', 'grand_total')

    # --- 2. SAVE & PRINT LOGIC ---
    def response_add(self, request, obj, post_url_continue=None):
        if "_save_print" in request.POST:
            self.message_user(request, "Invoice Saved. Opening Print Window...", messages.SUCCESS)
            url = reverse('admin:erp_invoice_change', args=[obj.pk])
            return HttpResponseRedirect(f"{url}?print_pdf=1")
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        if "_save_print" in request.POST:
            self.message_user(request, "Invoice Saved. Opening Print Window...", messages.SUCCESS)
            url = reverse('admin:erp_invoice_change', args=[obj.pk])
            return HttpResponseRedirect(f"{url}?print_pdf=1")
        return super().response_change(request, obj)

    # --- 3. DASHBOARD BUTTONS ---
    def pdf_button(self, obj):
        return format_html(
            '<span style="white-space: nowrap;">'
            '<a class="button" href="{}">PDF</a>&nbsp;'
            '<a class="button" href="{}" style="background-color:#28a745;">Excel</a>'
            '</span>', 
            reverse('invoice_pdf', args=[obj.pk]), 
            reverse('invoice_excel', args=[obj.pk])
        )
    pdf_button.short_description = 'Actions'
    pdf_button.allow_tags = True

    # --- 4. CALCULATION ---
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        invoice = form.instance

        for item in invoice.items.all():
            item.save()

        total = sum(item.amount for item in invoice.items.all())
        cgst = sum(item.cgst for item in invoice.items.all())
        sgst = sum(item.sgst for item in invoice.items.all())
        igst = sum(item.igst for item in invoice.items.all())
        invoice.total_amount = total
        invoice.cgst_total = cgst
        invoice.sgst_total = sgst
        invoice.igst_total = igst
        invoice.grand_total = total + cgst + sgst + igst
        invoice.save()
    
    # --- 5. COMPACT FINANCIAL YEAR COLUMN ---
    def fy_display(self, obj):
        if obj.financial_year and len(obj.financial_year) == 9:
            fy = f"{obj.financial_year[2:4]}-{obj.financial_year[7:9]}"
            return format_html('<span style="white-space: nowrap;">{}</span>', fy)
        return obj.financial_year
    
    fy_display.short_description = "FY"

    # --- 6. CUSTOM DATE FORMAT ---
    def formatted_date(self, obj):
        if obj.date:
            date_str = obj.date.strftime('%d-%b-%y')
            return format_html('<span style="white-space: nowrap;">{}</span>', date_str)
        return "-"
    
    formatted_date.short_description = "Date"
    formatted_date.admin_order_field = 'date'

    # --- 7. COMPACT INVOICE NUMBER COLUMN ---
    def inv_num_display(self, obj):
        return obj.invoice_number
    
    inv_num_display.short_description = "Inv #"
    inv_num_display.admin_order_field = 'invoice_number'  # Keeps the column sortable

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['gst_stats'] = get_current_month_gst_stats(request.GET.get('month_year'))
        return super().changelist_view(request, extra_context=extra_context)

# --- FACTORY / PRODUCTION CONFIGURATION ---

class ProductionInputInline(admin.TabularInline):
    model = ProductionInput
    extra = 1
    autocomplete_fields = ['raw_material']

@admin.register(Production)
class ProductionAdmin(ImportExportModelAdmin):
    list_display = ('date', 'finished_good', 'output_qty', 'waste_qty', 'total_input_qty')
    list_filter = ('date', 'finished_good')
    inlines = [ProductionInputInline]
    
    def total_input_qty(self, obj):
        total = sum(item.quantity for item in obj.inputs.all())
        return f"{total} KGS"
    total_input_qty.short_description = "Total Input"

# --- PAYMENT ADMIN ---
@admin.register(PaymentReceived)
class PaymentAdmin(ImportExportModelAdmin):
    list_display = ('date', 'party', 'amount', 'mode', 'reference_number')
    list_filter = ('party', 'date', 'mode')
    search_fields = ('party__name', 'reference_number')

# --- CHALLAN ADMIN ---
class ChallanItemInline(admin.TabularInline):
    model = ChallanItem
    extra = 1
    fields = ('item_type', 'product', 'description', 'quantity', 'remarks')
    formfield_overrides = {
        models.TextField: {'widget': forms.Textarea(attrs={'rows': 2, 'cols': 35})},
    }
    autocomplete_fields = ['product']

@admin.register(DeliveryChallan)
class DeliveryChallanAdmin(ImportExportModelAdmin):
    list_display = (
        'ch_num_display', 'fy_display', 'formatted_date',
        'customer_unit_display', 'purchase_order', 'total_qty_display', 'pdf_button'
    )
    list_filter = ('financial_year', MonthYearFilter, 'date', 'customer')
    search_fields = ('challan_number', 'po_number', 'customer__name', 'vehicle_number')
    inlines = [ChallanItemInline]
    formfield_overrides = {
        models.TextField: {'widget': forms.Textarea(attrs={'rows': 2, 'cols': 50})},
    }
    autocomplete_fields = ['customer']

    fieldsets = [
        ('Actions', {
            'fields': ('print_in_form',)
        }),
        ('Challan Details', {
            'fields': (
                'challan_number', 'date', 'purchase_order',
                'customer', 'party_unit', 'po_number',
                'vehicle_number', 'job_work_nature'
            )
        }),
    ]
    readonly_fields = ('print_in_form',)
    class Media:
        js = ('admin/js/challan_po_autofill.js',)


    def print_in_form(self, obj):
        if obj and obj.pk:
            pdf_url = reverse('challan_pdf', args=[obj.pk])
            existing_inv = obj.invoices.first()
            if existing_inv:
                inv_url = reverse('admin:erp_invoice_change', args=[existing_inv.pk])
                inv_btn = format_html(
                    '&nbsp;<a href="{}" style="background-color:#28a745; color:white; padding:8px 15px; border-radius:5px; text-decoration:none; font-weight:bold;">'
                    'Open Invoice #{}</a>', inv_url, existing_inv.invoice_number
                )
            else:
                inv_url = reverse('create_invoice_from_challan', args=[obj.pk])
                inv_btn = format_html(
                    '&nbsp;<a href="{}" style="background-color:#28a745; color:white; padding:8px 15px; border-radius:5px; text-decoration:none; font-weight:bold;">'
                    '+ Create Invoice from Challan</a>', inv_url
                )
            return format_html(
                '<a href="{}" target="_blank" style="background-color:#417690; color:white; padding:8px 15px; border-radius:5px; text-decoration:none; font-weight:bold;">'
                'Print Challan PDF</a>{}', pdf_url, inv_btn
            )
        return "Save this challan first to print or create an invoice."
    print_in_form.short_description = "Actions"

    def ch_num_display(self, obj):
        return obj.challan_number
    ch_num_display.short_description = "Ch #"
    ch_num_display.admin_order_field = 'challan_number'

    def fy_display(self, obj):
        if obj.financial_year and len(obj.financial_year) == 9:
            fy = f"{obj.financial_year[2:4]}-{obj.financial_year[7:9]}"
            return format_html('<span style="white-space: nowrap;">{}</span>', fy)
        return obj.financial_year
    fy_display.short_description = "FY"

    def formatted_date(self, obj):
        return format_html('<span style="white-space: nowrap;">{}</span>', obj.date.strftime('%d-%b-%y'))
    formatted_date.short_description = "Date"
    formatted_date.admin_order_field = 'date'

    def customer_unit_display(self, obj):
        if obj.party_unit:
            return f"{obj.customer.name} ({obj.party_unit.unit_name})"
        return obj.customer.name
    customer_unit_display.short_description = "Customer / Unit"

    def total_qty_display(self, obj):
        return format_html('<span style="white-space: nowrap;">{} (Bill: {})</span>', obj.total_qty, obj.billable_qty)
    total_qty_display.short_description = "Total Qty"

    def pdf_button(self, obj):
        pdf_url = reverse('challan_pdf', args=[obj.pk])
        existing_inv = obj.invoices.first()
        if existing_inv:
            inv_url = reverse('admin:erp_invoice_change', args=[existing_inv.pk])
            inv_html = format_html('<a class="button" href="{}" style="background-color:#17a2b8;">Inv #{}</a>', inv_url, existing_inv.invoice_number)
        else:
            inv_url = reverse('create_invoice_from_challan', args=[obj.pk])
            inv_html = format_html('<a class="button" href="{}" style="background-color:#28a745;">+ Invoice</a>', inv_url)
        return format_html('<span style="white-space: nowrap;"><a class="button" href="{}" target="_blank">PDF</a>&nbsp;{}</span>', pdf_url, inv_html)
    pdf_button.short_description = 'Actions'

# --- CURRENT MONTH GST STATISTIC & PURCHASE INVOICES ---

def format_indian_currency(amount):
    amount = amount or Decimal('0.00')
    sign = '-' if amount < 0 else ''
    int_part, dec_part = f"{abs(amount):.2f}".split('.')
    if len(int_part) > 3:
        last_three = int_part[-3:]
        rest = int_part[:-3]
        parts = []
        while len(rest) > 2:
            parts.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.append(rest)
        int_part = ','.join(reversed(parts)) + ',' + last_three
    return f"{sign}{int_part}.{dec_part}"

def get_current_month_gst_stats(month_year=None):
    today = timezone.localdate()
    year, month = today.year, today.month
    if month_year:
        try:
            year, month = map(int, month_year.split('-'))
        except (ValueError, TypeError):
            pass

    sales_agg = Invoice.objects.filter(
        date__year=year, date__month=month
    ).aggregate(
        cgst=Sum('cgst_total'), sgst=Sum('sgst_total'), igst=Sum('igst_total')
    )
    purchase_agg = PurchaseInvoice.objects.filter(
        date__year=year, date__month=month
    ).aggregate(
        cgst=Sum('cgst_total'), sgst=Sum('sgst_total'), igst=Sum('igst_total')
    )

    out_cgst = sales_agg['cgst'] or Decimal('0.00')
    out_sgst = sales_agg['sgst'] or Decimal('0.00')
    out_igst = sales_agg['igst'] or Decimal('0.00')
    outward_gst = out_cgst + out_sgst + out_igst

    in_cgst = purchase_agg['cgst'] or Decimal('0.00')
    in_sgst = purchase_agg['sgst'] or Decimal('0.00')
    in_igst = purchase_agg['igst'] or Decimal('0.00')
    inward_gst = in_cgst + in_sgst + in_igst

    net_payable = outward_gst - inward_gst
    return {
        'month_label': datetime(year, month, 1).strftime('%B %Y'),
        'outward_gst': format_indian_currency(outward_gst),
        'inward_gst': format_indian_currency(inward_gst),
        'net_payable': net_payable,
        'net_abs': format_indian_currency(abs(net_payable)),
        'is_credit': net_payable < 0,
    }


def export_purchase_register(modeladmin, request, queryset):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Purchase"
    ws.append([
        'Date', 'Bill From', 'Bill No.', 'Description of Product', 'HSN/SAC',
        'Qty', 'Rate', 'Amount', 'CGST', 'SGST', 'IGST',
        'Total GST', 'Total Amount', 'TCS %', 'TCS Amt', 'G Total'
    ])

    for bill in queryset.order_by('date', 'id'):
        vendor_name = f"{bill.party_unit.unit_name} {bill.vendor.name}" if bill.party_unit else bill.vendor.name
        for item in bill.items.all():
            item_gst = item.cgst + item.sgst + item.igst
            with_gst = item.amount + item_gst
            tcs_amt = (with_gst * (bill.tcs_rate or Decimal('0.00'))) / Decimal('100')
            ws.append([
                bill.date.strftime('%d-%b-%y'),
                vendor_name,
                bill.invoice_number,
                item.description or (item.product.name if item.product else ''),
                item.hsn_code,
                float(item.quantity),
                float(item.rate),
                float(item.amount),
                float(item.cgst),
                float(item.sgst),
                float(item.igst),
                float(item_gst),
                float(with_gst),
                float(bill.tcs_rate),
                float(tcs_amt),
                float(with_gst + tcs_amt),
            ])

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename=Purchase_Register_{datetime.now().strftime("%Y-%m-%d")}.xlsx'
    wb.save(response)
    return response

export_purchase_register.short_description = "Export Purchase Register (Excel)"


class PurchaseItemInline(admin.TabularInline):
    model = PurchaseItem
    extra = 1
    autocomplete_fields = ['product']
    fields = ('product', 'description', 'hsn_code', 'quantity', 'rate', 'gst_rate', 'amount', 'cgst', 'sgst', 'igst')
    readonly_fields = ('amount', 'cgst', 'sgst', 'igst')


@admin.register(PurchaseInvoice)
class PurchaseInvoiceAdmin(ImportExportModelAdmin):
    change_list_template = "admin/erp/gst_changelist.html"
    list_display = (
        'formatted_date', 'vendor_display', 'invoice_number',
        'taxable_total', 'gst_total', 'tcs_amount', 'grand_total'
    )
    list_filter = ('financial_year', MonthYearFilter, 'date', 'vendor')
    search_fields = ('invoice_number', 'vendor__name', 'items__description')
    autocomplete_fields = ['vendor']
    inlines = [PurchaseItemInline]
    actions = [export_purchase_register]
    readonly_fields = ('taxable_total', 'cgst_total', 'sgst_total', 'igst_total', 'gst_total', 'tcs_amount', 'grand_total')

    fieldsets = [
        ('Bill Details', {
            'fields': ('date', 'vendor', 'party_unit', 'invoice_number', 'tcs_rate', 'remarks')
        }),
        ('Totals (Auto-Calculated on Save)', {
            'fields': ('taxable_total', 'cgst_total', 'sgst_total', 'igst_total', 'gst_total', 'tcs_amount', 'grand_total')
        }),
    ]

    def formatted_date(self, obj):
        return format_html('<span style="white-space: nowrap;">{}</span>', obj.date.strftime('%d-%b-%y'))
    formatted_date.short_description = "Date"
    formatted_date.admin_order_field = 'date'

    def vendor_display(self, obj):
        if obj.party_unit:
            return f"{obj.vendor.name} ({obj.party_unit.unit_name})"
        return obj.vendor.name
    vendor_display.short_description = "Bill From"

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        for item in form.instance.items.all():
            item.save()
        form.instance.recalculate_totals()

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['gst_stats'] = get_current_month_gst_stats(request.GET.get('month_year'))
        return super().changelist_view(request, extra_context=extra_context)