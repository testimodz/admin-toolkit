(function () {
  var body = document.getElementById('items');
  if (!body) return;
  var tpl = document.getElementById('row-tpl');
  var fmt = function (n) { return 'Rp ' + Math.round(n).toLocaleString('id-ID'); };
  var val = function (el) { return el ? (parseFloat(el.value) || 0) : 0; };

  function recalc() {
    var out = document.getElementById('sub');
    if (!out) return;
    var sub = 0;
    body.querySelectorAll('tr').forEach(function (r) {
      var t = Math.round(val(r.querySelector('[name=qty]')) * val(r.querySelector('[name=harga]')));
      r.querySelector('.line').textContent = fmt(t);
      sub += t;
    });
    var dasar = Math.max(sub - val(document.querySelector('[name=diskon]')), 0);
    var pajak = Math.round(dasar * val(document.querySelector('[name=ppn]')) / 100);
    out.textContent = fmt(sub);
    document.getElementById('grand').textContent = fmt(dasar + pajak);
  }

  document.getElementById('add-row').addEventListener('click', function () {
    body.appendChild(tpl.content.cloneNode(true));
    body.lastElementChild.querySelector('input').focus();
    recalc();
  });
  body.addEventListener('click', function (e) {
    if (!e.target.classList.contains('rm')) return;
    var row = e.target.closest('tr');
    if (body.querySelectorAll('tr').length > 1) row.remove();
    else row.querySelectorAll('input').forEach(function (i) { i.value = ''; });
    recalc();
  });
  document.addEventListener('input', recalc);
  recalc();
})();
