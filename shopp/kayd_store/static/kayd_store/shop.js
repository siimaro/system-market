(function () {
  var body = document.body;
  var toggle = document.getElementById("nav-toggle");
  var overlay = document.getElementById("nav-overlay");
  var sidebar = document.getElementById("app-sidebar");

  function isMobile() {
    return window.matchMedia("(max-width: 767px)").matches;
  }

  function isTablet() {
    return window.matchMedia("(min-width: 768px) and (max-width: 1023px)").matches;
  }

  function setNavOpen(open) {
    body.classList.toggle("nav-open", open);
    if (toggle) {
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    }
    if (overlay) {
      overlay.hidden = !open;
    }
  }

  function closeNav() {
    setNavOpen(false);
  }

  if (toggle) {
    toggle.addEventListener("click", function () {
      setNavOpen(!body.classList.contains("nav-open"));
    });
  }
  if (overlay) {
    overlay.addEventListener("click", closeNav);
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      closeNav();
    }
  });
  if (sidebar) {
    sidebar.addEventListener("click", function (event) {
      var link = event.target.closest("a");
      if (link && (isMobile() || isTablet())) {
        closeNav();
      }
    });
  }
  window.addEventListener("resize", function () {
    if (!isMobile() && !isTablet()) {
      closeNav();
    }
  });

  document.querySelectorAll("table").forEach(function (table) {
    if (table.closest(".pos-print-sheet, .invoice-sheet, .sheet, .stmt-sheet, .rl-sheet")) {
      return;
    }
    var headers = Array.prototype.map.call(table.querySelectorAll("thead th"), function (th) {
      return (th.textContent || "").trim();
    });
    if (!headers.length) {
      return;
    }
    table.classList.add("is-stackable");
    table.querySelectorAll("tbody tr").forEach(function (row) {
      Array.prototype.forEach.call(row.children, function (cell, index) {
        if (cell.tagName !== "TD" && cell.tagName !== "TH") {
          return;
        }
        var label = headers[index] || "";
        if (label) {
          cell.setAttribute("data-label", label);
        }
      });
    });
  });

  var cartJump = document.getElementById("pos-cart-jump");
  var cartForm = document.getElementById("pos-form");
  if (cartJump && cartForm) {
    cartJump.addEventListener("click", function () {
      cartForm.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    if ("IntersectionObserver" in window) {
      var cartWatch = new IntersectionObserver(function (entries) {
        cartJump.hidden = entries[0].isIntersecting;
      }, { threshold: 0.2 });
      cartWatch.observe(cartForm);
    }
  }

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {});
    });
  }
})();
