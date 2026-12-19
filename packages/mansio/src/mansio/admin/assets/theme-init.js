// Theme initialization — runs before body to prevent flash
(function() {
    var theme = localStorage.getItem('mansio-theme') || 'auto';
    var media = window.matchMedia('(prefers-color-scheme: dark)');
    function applyMode(value) {
        var dark = value === 'auto' ? media.matches : value === 'dark';
        document.documentElement.dataset.mode = dark ? 'dark' : 'light';
    }
    if (theme === 'dark') {
        document.documentElement.dataset.theme = 'dark';
    } else if (theme === 'light') {
        document.documentElement.dataset.theme = 'light';
    } else {
        document.documentElement.removeAttribute('data-theme');
    }
    applyMode(theme);
    media.addEventListener('change', function() {
        if ((localStorage.getItem('mansio-theme') || 'auto') === 'auto') applyMode('auto');
    });
})();
