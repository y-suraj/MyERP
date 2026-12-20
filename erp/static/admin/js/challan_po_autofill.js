(function () {
    function setSelectValue(field, val, label) {
        if (!field || !val) return;
        var valStr = String(val);
        if (!field.querySelector('option[value="' + valStr + '"]')) {
            field.add(new Option(label || valStr, valStr, true, true));
        }
        field.value = valStr;
        if (window.django && window.django.jQuery) {
            window.django.jQuery(field).trigger('change');
        }
    }

    function autofillFromPO(poId) {
        if (!poId) return;

        fetch(`/api/po/${poId}/`, { cache: 'no-store' })
            .then(function (res) {
                if (!res.ok) throw new Error('HTTP ' + res.status);
                return res.json();
            })
            .then(function (data) {
                var poNumField = document.getElementById('id_po_number');
                var customerField = document.getElementById('id_customer');
                var unitField = document.getElementById('id_party_unit');
                var productField =
                    document.getElementById('id_items-0-product') ||
                    document.querySelector('select[name$="-0-product"]');

                if (poNumField && data.po_number) poNumField.value = data.po_number;
                if (customerField && data.customer_id) {
                    setSelectValue(customerField, data.customer_id, data.customer_name);
                }
                if (unitField) {
                    unitField.value = data.party_unit_id ? String(data.party_unit_id) : '';
                }
                if (productField && data.product_id) {
                    setSelectValue(productField, data.product_id, data.product_name);
                }
            })
            .catch(function (err) {
                console.error('PO autofill failed:', err);
            });
    }

    document.addEventListener('DOMContentLoaded', function () {
        var poSelect = document.getElementById('id_purchase_order');
        if (!poSelect) return;

        poSelect.addEventListener('change', function () {
            autofillFromPO(this.value);
        });
    });
})();