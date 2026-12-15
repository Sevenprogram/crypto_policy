/* 竞品监控 · 交互脚本：主题切换、下拉自动提交、全选、危险操作确认 */
(function () {
  function setTheme(t) {
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem("theme", t); } catch (e) {}
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-theme-toggle]");
    if (btn) {
      setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
    }
  });

  document.addEventListener("change", function (e) {
    var el = e.target;
    if (el.matches("[data-autosubmit]") && el.form) el.form.submit();
    if (el.matches("[data-check-all]")) {
      var scope = el.form || document;
      scope.querySelectorAll('input[name="ids"]').forEach(function (x) { x.checked = el.checked; });
    }
  });

  document.addEventListener("submit", function (e) {
    var b = e.submitter;
    if (b && b.dataset.confirm && !window.confirm(b.dataset.confirm)) e.preventDefault();
  });
})();
