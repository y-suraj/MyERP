document.addEventListener('DOMContentLoaded', function () {
    const poSelect = document.getElementById('id_purchase_order');
    if (!poSelect) return;

    poSelect.addEventListener('change', function () {
        const poId = this.value;
        if (!poId) return;

        fetch(`/api/po/${poId}/`)
            .then(res => res.json())
            .then(data => {
                const poNumField = document.getElementById('id_po_number');
                const customerField = document.getElementById('id_customer');
                const unitField = document.getElementById('id_party_unit');

                if (poNumField && data.po_number) poNumField.value = data.po_number;
                if (customerField && data.customer_id) customerField.value = String(data.customer_id);
                if (unitField) unitField.value = data.party_unit_id ? String(data.party_unit_id) : '';
            })
            .catch(err => console.error('PO autofill failed:', err));
    });
});

