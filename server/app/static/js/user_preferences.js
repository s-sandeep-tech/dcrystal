// Values come from the authenticated server render, never shared browser storage.
(() => {
    const defaults = {appearance: 'system', table_density: 'comfortable', landing_page: '/', default_zoom: 100};
    window.userPreferences = {...defaults, ...window.userPreferences};
    const systemTheme = window.matchMedia('(prefers-color-scheme: dark)');
    window.applyUserPreferences = preferences => {
        window.userPreferences = {...defaults, ...preferences};
        const dark = preferences.appearance === 'dark' || (preferences.appearance === 'system' && systemTheme.matches);
        document.documentElement.classList.toggle('dark', dark);
        document.documentElement.classList.toggle('light', !dark);
        document.documentElement.style.colorScheme = dark ? 'dark' : 'light';
        document.documentElement.dataset.tableDensity = preferences.table_density;
    };
    systemTheme.addEventListener('change', () => window.applyUserPreferences(window.userPreferences));
    window.getDefaultReportZoom = () => window.userPreferences.default_zoom / 100;
    window.applyUserPreferences(window.userPreferences);
    // Reports using data-zoom read this as the initial value; manual controls then take over.
    document.addEventListener('DOMContentLoaded', () => {
        const zoom = window.getDefaultReportZoom();
        document.querySelectorAll('main[id]').forEach(main => main.setAttribute('data-zoom', zoom));
        if (typeof window.adjustZoom === 'function') window.adjustZoom(0);
        else if (typeof window.onlineAdjustZoom === 'function') window.onlineAdjustZoom(0);
        else if (typeof window.adjustPurchasePlanZoom === 'function') window.adjustPurchasePlanZoom(0);
    });
})();
