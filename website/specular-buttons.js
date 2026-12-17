/* SpecularButton-inspired glass edge lighting for the existing vanilla UI.
   Enhances native buttons without replacing their markup or event handlers. */
(function () {
  'use strict';

  var BUTTON_SELECTOR = 'button:not([data-no-specular])';
  var PROXIMITY = 280;
  var IDLE_INTENSITY = 0.4;
  var MAX_INTENSITY = 1.6;
  var buttons = new Set();
  var activeButton = null;
  var pointer = { x: 0, y: 0, known: false };
  var frame = 0;
  var reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function enhance(button) {
    if (!(button instanceof HTMLButtonElement) || button.classList.contains('specular-button')) return;
    var radius = getComputedStyle(button).borderTopLeftRadius || '8px';
    button.classList.add('specular-button');
    button.style.setProperty('--sb-radius', radius);
    button.style.setProperty('--sb-angle', '28deg');
    button.style.setProperty('--sb-level', button.disabled ? '0.12' : String(IDLE_INTENSITY));
    buttons.add(button);
  }

  function scan(root) {
    if (root.nodeType === 1 && root.matches && root.matches(BUTTON_SELECTOR)) enhance(root);
    if (root.querySelectorAll) root.querySelectorAll(BUTTON_SELECTOR).forEach(enhance);
  }

  function angleFor(x, y, rect) {
    var nearestX = Math.max(rect.left, Math.min(rect.right, x));
    var nearestY = Math.max(rect.top, Math.min(rect.bottom, y));
    var dx = nearestX - (rect.left + rect.width / 2);
    var dy = nearestY - (rect.top + rect.height / 2);
    if (Math.abs(dx) + Math.abs(dy) < 0.5) dy = -1;
    var angle = Math.atan2(dx, -dy) * 180 / Math.PI;
    return (angle + 360) % 360;
  }

  function resetActive() {
    if (activeButton && activeButton.isConnected) {
      activeButton.style.setProperty('--sb-level', activeButton.disabled ? '0.12' : String(IDLE_INTENSITY));
    }
    activeButton = null;
  }

  function updatePointer() {
    frame = 0;
    if (!pointer.known || reduceMotion) {
      resetActive();
      return;
    }
    var nearest = null;
    var nearestDistance = Infinity;
    var nearestAngle = 28;

    buttons.forEach(function (button) {
      if (!button.isConnected) {
        buttons.delete(button);
        return;
      }
      if (button.disabled || button.hidden || button.getAttribute('aria-hidden') === 'true') return;
      var rect = button.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      var dx = Math.max(rect.left - pointer.x, 0, pointer.x - rect.right);
      var dy = Math.max(rect.top - pointer.y, 0, pointer.y - rect.bottom);
      var distance = Math.hypot(dx, dy);
      if (distance < nearestDistance && distance <= PROXIMITY) {
        nearest = button;
        nearestDistance = distance;
        nearestAngle = angleFor(pointer.x, pointer.y, rect);
      }
    });

    if (nearest !== activeButton) resetActive();
    activeButton = nearest;
    if (nearest) {
      var proximity = Math.max(0, 1 - nearestDistance / PROXIMITY);
      var intensity = IDLE_INTENSITY + (MAX_INTENSITY - IDLE_INTENSITY) * proximity * proximity * (3 - 2 * proximity);
      nearest.style.setProperty('--sb-angle', nearestAngle.toFixed(2) + 'deg');
      nearest.style.setProperty('--sb-level', String(intensity));
    }
  }

  function onPointerMove(event) {
    if (event.pointerType === 'touch') return;
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    pointer.known = true;
    if (!frame) frame = requestAnimationFrame(updatePointer);
  }

  function updateNavMarker(nav) {
    var selected = nav.querySelector('a[aria-current="page"], a[aria-current="true"], a[aria-selected="true"]');
    if (!selected) {
      nav.style.setProperty('--bm-marker-visible', '0');
      return;
    }
    var navRect = nav.getBoundingClientRect();
    var rect = selected.getBoundingClientRect();
    if (!rect.height || !navRect.height) return;
    nav.style.setProperty('--bm-marker-y', (rect.top - navRect.top + nav.scrollTop + rect.height / 2 - 8) + 'px');
    nav.style.setProperty('--bm-marker-visible', '1');
  }

  function updateAllNavMarkers() {
    document.querySelectorAll('#nav').forEach(updateNavMarker);
  }

  scan(document);
  var mutationObserver = new MutationObserver(function (records) {
    records.forEach(function (record) {
      record.addedNodes.forEach(function (node) {
        if (node.nodeType === 1) scan(node);
      });
    });
    updateAllNavMarkers();
  });
  mutationObserver.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ['aria-current', 'aria-expanded', 'class', 'hidden'] });

  document.addEventListener('pointermove', onPointerMove, { passive: true });
  document.documentElement.addEventListener('pointerleave', function () {
    pointer.known = false;
    if (!frame) frame = requestAnimationFrame(updatePointer);
  });
  document.addEventListener('pointerdown', function (event) {
    var button = event.target.closest && event.target.closest(BUTTON_SELECTOR);
    if (button) {
      enhance(button);
      button.style.setProperty('--sb-level', '1.6');
    }
  }, true);
  window.addEventListener('resize', updateAllNavMarkers, { passive: true });
  window.addEventListener('load', updateAllNavMarkers, { once: true });
  requestAnimationFrame(updateAllNavMarkers);
})();
