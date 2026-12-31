/* Confirm a real browser page load without embedding request-specific data. */
(function () {
    'use strict';

    function getCookie(name) {
        const parts = ('; ' + document.cookie).split('; ' + name + '=');
        if (parts.length === 2) return parts.pop().split(';').shift();
        return null;
    }

    function sendVisit() {
        const token = getCookie('csrftoken') || '';
        if (!token) return;

        const data = new FormData();
        data.append('csrfmiddlewaretoken', token);
        data.append('path', window.location.pathname);

        if (navigator.sendBeacon && navigator.sendBeacon('/analytics/visit/', data)) {
            return;
        }

        fetch('/analytics/visit/', {
            method: 'POST',
            body: data,
            credentials: 'same-origin',
            cache: 'no-store',
            keepalive: true,
            headers: {'X-CSRFToken': token}
        }).catch(function () {});
    }

    if (document.readyState === 'complete') {
        sendVisit();
    } else {
        window.addEventListener('load', sendVisit, {once: true});
    }
}());
