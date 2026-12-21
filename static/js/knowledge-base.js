(function () {
    'use strict';
    document.querySelectorAll('.kb-submit-form').forEach(function (form) {
        form.addEventListener('submit', function (event) {
            if (form.dataset.submitting === 'true') {
                event.preventDefault();
                return;
            }
            form.dataset.submitting = 'true';
            form.setAttribute('aria-busy', 'true');
            form.querySelectorAll('button[type="submit"]').forEach(function (button) {
                button.dataset.originalLabel = button.textContent;
                button.disabled = true;
                button.textContent = button.dataset.busyLabel || '处理中…';
            });
            var status = document.getElementById('kb-submission-status');
            if (status) status.textContent = '正在处理请求，请稍候。';
        });
    });
    window.addEventListener('pageshow', function () {
        document.querySelectorAll('.kb-submit-form[data-submitting="true"]').forEach(function (form) {
            delete form.dataset.submitting;
            form.removeAttribute('aria-busy');
            form.querySelectorAll('button[data-original-label]').forEach(function (button) {
                button.disabled = false;
                button.textContent = button.dataset.originalLabel;
                delete button.dataset.originalLabel;
            });
        });
    });
}());
