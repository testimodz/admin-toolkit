// Perhitungan total slip gaji: field standar (gaji pokok, tunjangan, dll.)
// ditambah baris lain-lain, plus tambah-hapus baris.
(function () {
  var PENDAPATAN = ['gaji_pokok', 'tunjangan', 'uang_makan', 'lembur', 'bonus'];
  var POTONGAN = ['bpjs', 'pph', 'potongan_absen', 'potongan_lain'];
  var body = document.getElementById('items');
  if (!body) return;
  var tpl = document.getElementById('row-tpl');
  var fmt = function (n) { return 'Rp ' + Math.round(n).toLocaleString('id-ID'); };
  var val = function (el) { return el ? (parseFloat(el.value) || 0) : 0; };

  function recalc() {
    var pend = 0, pot = 0;
    PENDAPATAN.forEach(function (name) {
      var el = document.querySelector('[name="' + name + '"]');
      pend += val(el);
    });
    POTONGAN.forEach(function (name) {
      var el = document.querySelector('[name="' + name + '"]');
      pot += val(el);
    });
    body.querySelectorAll('tr').forEach(function (r) {
      var jenis = r.querySelector('[name=jenis]');
      var j = Math.round(val(r.querySelector('[name=jumlah]')));
      if (jenis && jenis.value === 'Potongan') pot += j;
      else pend += j;
    });
    var pphPersen = val(document.querySelector('[name=pph_persen]'));
    var pph = Math.round(pend * pphPersen / 100);
    pot += pph;
    var outPend = document.getElementById('pend');
    if (!outPend) return;
    outPend.textContent = fmt(pend);
    document.getElementById('pot').textContent = fmt(pot);
    document.getElementById('grand').textContent = fmt(pend - pot);
    var pphNominal = document.getElementById('pph-nominal');
    if (pphNominal) pphNominal.value = fmt(pph);
  }

  document.getElementById('add-row').addEventListener('click', function () {
    body.appendChild(tpl.content.cloneNode(true));
    body.lastElementChild.querySelector('input[name=deskripsi]').focus();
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
  document.addEventListener('change', recalc);
  recalc();
})();
