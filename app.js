/* Greenfield Public School — Interactions & Micro-animations */
(function () {
  // Active nav highlight
  var p = location.pathname;
  document.querySelectorAll('.ap-links a').forEach(function (a) {
    var h = a.getAttribute('href');
    if (h === '/' ? p === '/' : (h === '/dash' ? /^\/(staff|me|teacher|students|teachers|calendar)/.test(p) : p.indexOf(h) === 0)) {
      a.classList.add('on');
    }
  });

  // Mobile nav toggle
  var burger = document.getElementById('ap-burger');
  var navLinks = document.getElementById('ap-links');
  if (burger && navLinks) {
    burger.addEventListener('click', function () {
      navLinks.classList.toggle('open');
    });
  }

  // IntersectionObserver for smooth Apple-style reveal
  var reveals = document.querySelectorAll('.reveal');
  if ('IntersectionObserver' in window && reveals.length) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) {
          e.target.classList.add('in');
          io.unobserve(e.target);
        }
      });
    }, { threshold: 0.12, rootMargin: '0px 0px -30px 0px' });
    reveals.forEach(function (el) { io.observe(el); });
  } else {
    reveals.forEach(function (el) { el.classList.add('in'); });
  }

  // Count-up animated metrics
  var counters = document.querySelectorAll('[data-count]');
  if ('IntersectionObserver' in window && counters.length) {
    var cio = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        var el = e.target;
        cio.unobserve(el);
        var target = parseFloat(el.getAttribute('data-count'));
        var suffix = el.getAttribute('data-suffix') || '';
        var prefix = el.getAttribute('data-prefix') || '';
        var dec = (el.getAttribute('data-count').split('.')[1] || '').length;
        var start = performance.now();
        var dur = 1100;
        function tick(now) {
          var t = Math.min(1, (now - start) / dur);
          var ease = 1 - Math.pow(1 - t, 3);
          var val = (target * ease).toFixed(dec);
          if (dec === 0) val = Number(val).toLocaleString('en-IN');
          el.textContent = prefix + val + suffix;
          if (t < 1) requestAnimationFrame(tick);
        }
        requestAnimationFrame(tick);
      });
    }, { threshold: 0.4 });
    counters.forEach(function (c) { cio.observe(c); });
  }

  // Segmented tabs (OS Preview & Academic Stage Explorer)
  document.querySelectorAll('[data-tabs]').forEach(function (group) {
    var btns = group.querySelectorAll('.seg-btn');
    var targetId = group.getAttribute('data-tabs');
    var container = document.getElementById(targetId);
    if (!container) return;
    btns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        var key = btn.getAttribute('data-tab');
        btns.forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
        container.querySelectorAll('[data-pane]').forEach(function (pane) {
          pane.classList.toggle('active', pane.getAttribute('data-pane') === key);
        });
      });
    });
  });

  // Stream explorer pills on Home
  var streamDetail = document.getElementById('stream-detail');
  var streamMap = {
    'PCM + CS': 'Physics, Chemistry, Mathematics & Python/AI Computer Science — engineered for IIT-JEE, BITSAT & tech careers.',
    'PCM + PE': 'Core engineering sciences paired with Physical Education & Olympiad coaching.',
    'PCB': 'Physics, Chemistry & Biology with dedicated NEET clinical & laboratory preparation.',
    'Commerce + Maths': 'Accountancy, Business Studies, Economics & Applied/Core Mathematics for CA, Finance & Management.',
    'Commerce': 'Practical Accountancy, Entrepreneurship, Economics & Business Law with real-world case studies.',
    'Humanities': 'Political Science, Psychology, History, Economics & Legal Studies for UPSC, Law & Liberal Arts.'
  };
  document.querySelectorAll('.stream-pill').forEach(function (pill) {
    pill.addEventListener('click', function () {
      document.querySelectorAll('.stream-pill').forEach(function (p) { p.classList.remove('active'); });
      pill.classList.add('active');
      if (streamDetail && streamMap[pill.dataset.stream]) {
        streamDetail.textContent = streamMap[pill.dataset.stream];
      }
    });
  });

  // FAQ Accordion
  document.querySelectorAll('.faq-q').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var item = btn.closest('.faq-item');
      var wasOpen = item.classList.contains('open');
      document.querySelectorAll('.faq-item').forEach(function (i) { i.classList.remove('open'); });
      if (!wasOpen) item.classList.add('open');
    });
  });

  // Image Lightbox
  var lb = document.getElementById('ap-lightbox');
  var lbImg = document.getElementById('ap-lightbox-img');
  if (lb && lbImg) {
    document.querySelectorAll('[data-zoom]').forEach(function (img) {
      img.addEventListener('click', function () {
        lbImg.src = img.getAttribute('src');
        lb.showModal();
      });
    });
  }
})();

// Global helper functions used by existing templates
function m(x) {
  var d = document.getElementById('m-' + x);
  if (d) d.showModal();
}

function ps(v) {
  var s = document.getElementById('sug');
  if (!s) return;
  s.innerHTML = '';
  if (!v) return;
  fetch('/people?q=' + encodeURIComponent(v))
    .then(function (r) { return r.json(); })
    .then(function (a) {
      a.forEach(function (p) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'ac-item';
        var tag = p.role === 'teacher' ? 'Teacher' : ('Class ' + (p.cls || '') + (p.sec || ''));
        b.textContent = p.name + ' · ' + tag + ' (' + p.uid + ')';
        b.onclick = function () { pick(p.uid, p.name + ' (' + p.uid + ')'); b.remove(); };
        s.appendChild(b);
      });
    });
}

function suggestId(inputEl, listId, role) {
  var box = document.getElementById(listId);
  if (!box) return;
  var v = inputEl.value.trim();
  box.innerHTML = '';
  if (!v) return;
  var url = '/people?q=' + encodeURIComponent(v) + (role ? '&role=' + encodeURIComponent(role) : '');
  fetch(url)
    .then(function (r) { return r.json(); })
    .then(function (a) {
      a.slice(0, 8).forEach(function (p) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'ac-item';
        var tag = p.role === 'teacher' ? 'Teacher' : ('Class ' + (p.cls || '') + (p.sec || ''));
        b.textContent = p.name + ' · ' + tag + ' · ' + p.uid;
        b.onclick = function () { inputEl.value = p.uid; box.innerHTML = ''; };
        box.appendChild(b);
      });
    });
}

function pick(u, t) {
  var c = document.getElementById('chips');
  if (!c || document.getElementById('c-' + u)) return;
  var e = document.createElement('span');
  e.id = 'c-' + u;
  e.className = 'btn sm';
  e.style.margin = '0.25rem';
  e.textContent = t + ' \u00d7';
  var i = document.createElement('input');
  i.type = 'hidden';
  i.name = 'who';
  i.value = u;
  e.appendChild(i);
  e.onclick = function () { e.remove(); };
  c.appendChild(e);
}
