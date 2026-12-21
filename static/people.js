// Mengisi alamat otomatis saat nama dipilih dari Data Kontak,
// dan menawarkan menyimpan nama baru ke Data Kontak.
(function () {
  document.querySelectorAll('input[list]').forEach(function (input) {
    var list = document.getElementById(input.getAttribute('list'));
    var form = input.form;
    if (!list || !form) return;
    var addr = form.querySelector('[name=alamat]') || form.querySelector('[name=alamat_tujuan]');
    var flag = form.querySelector('[data-new-person]');
    if (!addr && !flag) return;

    function find(value) {
      var v = value.trim().toLowerCase(), hit = null;
      list.querySelectorAll('option').forEach(function (o) { if (o.value.toLowerCase() === v) hit = o; });
      return hit;
    }
    function sync() {
      var v = input.value.trim(), hit = find(v);
      if (hit && addr && !addr.value.trim()) addr.value = hit.getAttribute('data-alamat') || '';
      if (flag) flag.hidden = !v || !!hit;
    }
    input.addEventListener('input', sync);
    input.addEventListener('change', sync);
    sync();
  });
})();
