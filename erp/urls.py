from django.urls import path
from . import views

urlpatterns = [
    path('invoice/<int:invoice_id>/pdf/', views.generate_invoice_pdf, name='invoice_pdf'),
    path('invoice/<int:invoice_id>/excel/', views.generate_invoice_excel, name='invoice_excel'),
    path('import/', views.import_page, name='import_page'),  # <--- NEW LINE
    path('challan/<int:challan_id>/pdf/', views.generate_challan_pdf, name='challan_pdf'),
    path('challan/<int:challan_id>/pdf/', views.generate_challan_pdf, name='challan_pdf'),
    path('challan/<int:challan_id>/create-invoice/', views.create_invoice_from_challan, name='create_invoice_from_challan'),
    path('api/po/<int:po_id>/', views.po_details_api, name='po_details_api'),
]