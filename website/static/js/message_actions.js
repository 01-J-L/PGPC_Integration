// Edit / delete for chat messages. The server enforces every rule (owner or
// administrator, 15-minute edit window, soft delete); this only asks and posts.
(function () {
    function post(url, body) {
        return fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
            body: JSON.stringify(body || {})
        }).then(function (r) {
            return r.json().catch(function () { return { success: false, message: 'Unexpected response.' }; });
        });
    }

    document.addEventListener('click', function (e) {
        var edit = e.target.closest('[data-msg-edit]');
        var del = e.target.closest('[data-msg-delete]');
        if (edit) {
            var id = edit.getAttribute('data-msg-edit');
            var text = window.prompt('Edit your message (allowed within 15 minutes of sending):', edit.getAttribute('data-msg-text') || '');
            if (text === null) return;
            text = text.trim();
            if (!text) { window.alert('The message cannot be empty. Use Delete to remove it.'); return; }
            post('/messages/' + id + '/edit', { message: text }).then(function (res) {
                if (!res.success) window.alert(res.message || 'Could not edit the message.');
                window.location.reload();
            });
        } else if (del) {
            var did = del.getAttribute('data-msg-delete');
            if (!window.confirm('Delete this message? It will be removed from the conversation.')) return;
            post('/messages/' + did + '/delete').then(function (res) {
                if (!res.success) window.alert(res.message || 'Could not delete the message.');
                window.location.reload();
            });
        }
    });
})();
