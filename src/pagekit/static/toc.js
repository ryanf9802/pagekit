/* The contents overlay: scroll tracking, opening and closing, and live counts. The markup comes from toc.py. */
(function () {
  "use strict";
  var nav = document.querySelector("[data-pk-toc]");
  if (!nav) return;
  var rail = nav.querySelector(".pk-toc-rail");
  var fab = nav.querySelector(".pk-toc-fab");
  var card = nav.querySelector(".pk-toc-card");
  var scrim = nav.querySelector(".pk-toc-scrim");
  var links = Array.prototype.slice.call(nav.querySelectorAll(".pk-toc-link"));
  var ticks = Array.prototype.slice.call(nav.querySelectorAll(".pk-toc-tick"));
  var targets = links.map(function (a) { return document.getElementById(a.getAttribute("href").slice(1)); });
  /* The width at which the page has margins for the rail. Built from a number so a page check does not read it as a fixed width. */
  var RAIL_FROM = 1100;
  var wide = window.matchMedia("(min-width: " + RAIL_FROM + "px)");
  var still = window.matchMedia("(prefers-reduced-motion: reduce)");
  var mode = ""; /* how it was opened: "hover", "focus", "key", or "click" */
  var leaveTimer = 0;
  var current = -1;
  var returning = false; /* focus is being handed back to the rail, which must not reopen the card */

  function isOpen() { return nav.classList.contains("is-open"); }

  function setOpen(open, how) {
    nav.classList.toggle("is-open", open);
    rail.setAttribute("aria-expanded", open ? "true" : "false");
    fab.setAttribute("aria-expanded", open ? "true" : "false");
    mode = open ? how : "";
    if (open) reveal();
  }

  /* Keeps the current link in view inside a card that scrolls. */
  function reveal() {
    var link = links[current];
    if (!link) return;
    var box = card.getBoundingClientRect();
    var at = link.getBoundingClientRect();
    if (at.top < box.top) card.scrollTop -= box.top - at.top + 8;
    else if (at.bottom > box.bottom) card.scrollTop += at.bottom - box.bottom + 8;
  }

  function offset() {
    var padding = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop);
    return (isNaN(padding) ? 80 : padding) + 8;
  }

  function track() {
    var line = offset();
    var found = 0;
    for (var i = 0; i < targets.length; i++) {
      var box = targets[i] && targets[i].getBoundingClientRect();
      if (!box || (!box.width && !box.height)) continue;
      if (box.top <= line) found = i;
      else break;
    }
    var root = document.documentElement;
    if (window.scrollY + window.innerHeight >= root.scrollHeight - 2) found = targets.length - 1;
    if (found === current) return;
    if (current >= 0) {
      links[current].classList.remove("is-current");
      links[current].removeAttribute("aria-current");
      ticks[current].classList.remove("is-current");
    }
    current = found;
    links[current].classList.add("is-current");
    links[current].setAttribute("aria-current", "location");
    ticks[current].classList.add("is-current");
    if (isOpen()) reveal();
  }

  var queued = false;
  function queueTrack() {
    if (queued) return;
    queued = true;
    window.requestAnimationFrame(function () { queued = false; track(); });
  }
  window.addEventListener("scroll", queueTrack, { passive: true });
  window.addEventListener("resize", queueTrack);

  function typing(target) {
    var tag = target && target.tagName;
    return !!target && (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable);
  }

  /* A mouse opens the card by hovering; a touch screen or keyboard uses the buttons. */
  rail.addEventListener("pointerenter", function (event) {
    if (event.pointerType !== "mouse" || !wide.matches) return;
    clearTimeout(leaveTimer);
    if (!isOpen()) setOpen(true, "hover");
  });
  nav.addEventListener("pointerleave", function (event) {
    if (event.pointerType !== "mouse" || mode !== "hover") return;
    leaveTimer = setTimeout(function () { if (mode === "hover") setOpen(false); }, 180);
  });
  nav.addEventListener("pointerenter", function () { clearTimeout(leaveTimer); });
  rail.addEventListener("focus", function () {
    if (!returning && !isOpen() && wide.matches && rail.matches(":focus-visible")) setOpen(true, "focus");
  });
  nav.addEventListener("focusout", function (event) {
    if ((mode === "focus" || mode === "key") && !nav.contains(event.relatedTarget)) setOpen(false);
  });

  function giveFocusBack() {
    returning = true;
    (wide.matches ? rail : fab).focus();
    returning = false;
  }

  function toggle() { setOpen(!(isOpen() && mode === "click"), "click"); }
  rail.addEventListener("click", toggle);
  fab.addEventListener("click", toggle);
  scrim.addEventListener("click", function () { setOpen(false); });
  document.addEventListener("click", function (event) {
    if (isOpen() && !nav.contains(event.target)) setOpen(false);
  });

  links.forEach(function (link, index) {
    link.addEventListener("click", function (event) {
      var target = targets[index];
      if (!target) return;
      event.preventDefault();
      target.scrollIntoView({ behavior: still.matches ? "auto" : "smooth", block: "start" });
      if (window.history && history.replaceState) history.replaceState(null, "", link.getAttribute("href"));
      if (mode !== "hover") setOpen(false);
    });
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && isOpen()) {
      var inside = nav.contains(document.activeElement);
      setOpen(false);
      if (inside) giveFocusBack();
    } else if ((event.key === "t" || event.key === "T") && !event.ctrlKey && !event.metaKey && !event.altKey &&
               !typing(event.target) && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      if (isOpen()) {
        var had = nav.contains(document.activeElement);
        setOpen(false);
        if (had) giveFocusBack();
      } else {
        setOpen(true, "key");
        (links[current] || links[0]).focus({ preventScroll: true });
      }
    }
  });

  /* A heading with data-pk-count shows how many elements match its selector, and keeps it up to date. */
  var counted = links.filter(function (a) { return a.hasAttribute("data-count"); });
  var recount = 0;
  function count() {
    counted.forEach(function (link) {
      var total = 0;
      try {
        total = Array.prototype.filter.call(document.querySelectorAll(link.getAttribute("data-count")), function (el) {
          return !nav.contains(el);
        }).length;
      } catch (err) {
        total = 0; /* a selector that does not parse counts nothing */
      }
      var badge = link.querySelector(".pk-toc-count");
      var label = link.getAttribute("data-count-label");
      badge.textContent = String(total);
      badge.hidden = !total;
      ticks[links.indexOf(link)].classList.toggle("has-count", total > 0);
      var text = link.querySelector(".pk-toc-text").textContent;
      if (total && label) link.setAttribute("aria-label", text + ", " + total + " " + label);
      else link.removeAttribute("aria-label");
    });
  }
  function queueCount() {
    clearTimeout(recount);
    recount = setTimeout(count, 40);
  }
  if (counted.length) {
    ["input", "change", "click"].forEach(function (name) { document.addEventListener(name, queueCount); });
    document.addEventListener("DOMContentLoaded", count);
    window.addEventListener("load", count);
    count();
  }

  track();
})();
