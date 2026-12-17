(() => {
  const choices = [
    { id: 'light', name: '浅色', colors: ['#f5faff', '#fc6996'] },
    { id: 'dark', name: '深色', colors: ['#232e46', '#71caff'] },
    { id: 'system', name: '跟随系统', colors: ['#f5faff', '#232e46'] }
  ];
  const key = 'bili-toolbox-appearance';
  const darkOS = matchMedia('(prefers-color-scheme: dark)');
  let mode = 'light';
  try {
    const saved = localStorage.getItem(key);
    if (choices.some(option => option.id === saved)) mode = saved;
  } catch {}
  let lastTheme;
  let sync = Promise.resolve();
  function apply() {
    const theme = mode === 'system' ? (darkOS.matches ? 'dark' : 'light') : mode;
    document.documentElement.dataset.theme = theme;
    if (lastTheme !== theme) {
      lastTheme = theme;
      sync = sync.then(() => fetch('/api/appearance', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({theme}), cache:'no-store'
      })).catch(() => { lastTheme = null; });
    }
    document.querySelectorAll('[data-mode]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
    });
  }
  apply();
  darkOS.addEventListener('change', apply);
  window.addEventListener('storage', event => {
    if (event.key === key && choices.some(option => option.id === event.newValue)) {
      mode = event.newValue;
      apply();
    }
  });
  document.addEventListener('DOMContentLoaded', () => {
    const toggle = document.getElementById('themeToggle');
    const menu = document.getElementById('themes');
    function closeThemes() {
      menu.hidden = true;
      toggle.setAttribute('aria-expanded','false');
    }
    for (const option of choices) {
      const button = document.createElement('button');
      button.dataset.mode = option.id;
      const swatch = document.createElement('i');
      swatch.style.background = 'linear-gradient(125deg,' + option.colors[0] + ' 50%,' + option.colors[1] + ' 50%)';
      button.append(swatch, option.name);
      button.onclick = () => {
        mode = option.id;
        try { localStorage.setItem(key, mode); } catch {}
        apply();
        closeThemes();
        toggle.focus();
      };
      menu.append(button);
    }
    apply();
    toggle.onclick = () => {
      if (menu.hidden) {
        menu.hidden = false;
        toggle.setAttribute('aria-expanded','true');
      } else closeThemes();
    };
    document.addEventListener('click', event => {
      if (!event.target.closest('.theme-wrap')) closeThemes();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        if (!menu.hidden) { closeThemes(); toggle.focus(); }
      }
    });
    const pages = document.querySelectorAll('nav [data-page]');
    function showPage() {
      const anchor = location.hash.slice(1);
      const active = ['gif', 'video'].includes(anchor) ? anchor : 'live';
      pages.forEach(button => {
        const selected = button.dataset.page === active;
        button.setAttribute('aria-pressed', String(selected));
        document.getElementById(button.dataset.page + 'Page').hidden = !selected;
      });
    }
    pages.forEach(button => {
      button.onclick = () => {
        if (location.hash !== '#' + button.dataset.page) location.hash = button.dataset.page;
      };
    });
    window.addEventListener('hashchange', showPage);
    showPage();
  });
})();
