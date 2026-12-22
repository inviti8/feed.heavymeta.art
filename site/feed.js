// Marks the page as scripted (so "Show more" can hide later cards) and wires the two buttons.
document.documentElement.classList.add('js');
document.addEventListener('DOMContentLoaded', function () {
  var size = Number(document.body.dataset.pageSize) || 48;
  var more = document.getElementById('more');
  if (more) {
    more.hidden = false;
    more.addEventListener('click', function () {
      var waiting = document.querySelectorAll('.card.more');
      for (var i = 0; i < waiting.length && i < size; i++) waiting[i].classList.remove('more');
      if (waiting.length <= size) more.hidden = true;
    });
  }
  document.addEventListener('click', function (event) {
    var button = event.target.closest ? event.target.closest('.reveal') : null;
    if (!button) return;
    button.closest('.card').classList.add('revealed');
    button.remove();
  });
});
