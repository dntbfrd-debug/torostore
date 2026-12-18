// TORO STORE — Архив: edit/restore/delete + таймеры скидок
var editingAvitoId = null;

function openEditModal(avitoId) {
    editingAvitoId = avitoId;
    document.getElementById('editTitle').textContent = 'РЕДАКТИРОВАТЬ ' + avitoId;
    fetch('/stone/admin/api/product/' + avitoId).then(function(r){return r.json()}).then(function(p){
        if (p.error) { alert(p.error); return; }
        document.getElementById('eForm-title').value = p.title || '';
        document.getElementById('eForm-price').value = p.price || '';
        document.getElementById('eForm-size').value = p.size || '';
        document.getElementById('eForm-season').value = p.season || '';
        document.getElementById('eForm-art').value = p.art || '';
        document.getElementById('eForm-condition').value = p.condition || '';
        document.getElementById('eForm-category').value = p.category || '';
        document.getElementById('eForm-description').value = p.description || '';
        document.getElementById('eForm-avito_url').value = p.avito_url || '';
    });
    document.getElementById('editOverlay').classList.add('show');
    document.body.style.overflow = 'hidden';
}

function closeEditModal() {
    document.getElementById('editOverlay').classList.remove('show');
    document.body.style.overflow = '';
    editingAvitoId = null;
    document.getElementById('editFormStatus').style.display = 'none';
}

function submitEditForm() {
    var data = {
        avito_id: editingAvitoId || '',
        title: document.getElementById('eForm-title').value.trim(),
        price: parseInt(document.getElementById('eForm-price').value) || 0,
        size: document.getElementById('eForm-size').value.trim(),
        season: document.getElementById('eForm-season').value.trim(),
        art: document.getElementById('eForm-art').value.trim(),
        condition: document.getElementById('eForm-condition').value,
        description: document.getElementById('eForm-description').value.trim(),
        category: document.getElementById('eForm-category').value,
        avito_url: document.getElementById('eForm-avito_url').value.trim()
    };
    if (!data.title) { showEditStatus('Введите название', false); return; }
    fetch('/stone/admin/api/update', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(data)
    }).then(function(r) { return r.json(); }).then(function(d) {
        if (d.success) {
            showEditStatus('Сохранено!', true);
            setTimeout(function(){ window.location.reload(); }, 500);
        } else {
            showEditStatus(d.error || 'Ошибка', false);
        }
    }).catch(function(){ showEditStatus('Ошибка сети', false); });
}

function showEditStatus(msg, ok) {
    var el = document.getElementById('editFormStatus');
    el.textContent = msg;
    el.style.display = 'block';
    el.style.color = ok ? '#4ade80' : '#ff6b5a';
}

function restoreProduct(avitoId) {
    fetch('/stone/admin/api/restore', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({avito_id: avitoId})
    }).then(function(r){return r.json()}).then(function(d){
        if(d.success){
            var card = document.getElementById('card-'+avitoId);
            if(card){card.style.opacity='0';card.style.transition='opacity .3s';setTimeout(function(){card.remove()},300)}
        } else {alert(d.error)}
    })
}

function deleteProduct(avitoId) {
    if(!confirm('Удалить товар '+avitoId+' безвозвратно?')) return;
    fetch('/stone/admin/api/delete', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({avito_id: avitoId})
    }).then(function(r){return r.json()}).then(function(d){
        if(d.success){
            var card = document.getElementById('card-'+avitoId);
            if(card){card.style.opacity='0';card.style.transition='opacity .3s';setTimeout(function(){card.remove()},300)}
        } else {alert(d.error)}
    })
}

function updateDiscountTimers(){
    var stickers = document.querySelectorAll('.discount-sticker[data-discount-ends]');
    var now = Date.now();
    stickers.forEach(function(s){
        var ends = s.getAttribute('data-discount-ends');
        if(!ends) return;
        var endTime = new Date(ends + 'Z').getTime();
        var remaining = endTime - now;
        var timerEl = s.querySelector('.discount-timer');
        if(!timerEl) return;
        if(remaining <= 0){ s.style.display = 'none'; }
        else {
            var h = Math.floor(remaining / 3600000);
            var m = Math.floor((remaining % 3600000) / 60000);
            timerEl.textContent = h + 'ч ' + (m < 10 ? '0' : '') + m + 'м';
        }
    });
}
setInterval(updateDiscountTimers, 30000);
updateDiscountTimers();
