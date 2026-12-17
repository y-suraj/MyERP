document.addEventListener('DOMContentLoaded', function () {
    const poTypeField = document.getElementById('id_po_type');
    if (!poTypeField) return;

    const jobworkFieldset = document.querySelector('.jobwork-only-fieldset');
    const receiptsInline = document.getElementById('receipts-group');
    const poItemsInline = document.getElementById('po_items-group');

    function toggleSections() {
        const isJobwork = poTypeField.value === 'jobwork';
        if (jobworkFieldset) jobworkFieldset.style.display = isJobwork ? '' : 'none';
        if (receiptsInline) receiptsInline.style.display = isJobwork ? '' : 'none';
        if (poItemsInline) poItemsInline.style.display = isJobwork ? 'none' : '';
    }

    toggleSections();
    poTypeField.addEventListener('change', toggleSections);
});