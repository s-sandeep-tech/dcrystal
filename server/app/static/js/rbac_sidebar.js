(function () {
    const container = document.getElementById('dynamicSidebarMenu');
    if (!container) return;
    const ttl = 24 * 60 * 60 * 1000;
    let version = 0, menuRevision = 0, lastCheck = 0, activeKey, rendered, expiresAt = 0;

    // The token subject only partitions display data. The API checks access.
    function cacheKey(token) {
        try {
            const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
            const { sub, exp } = JSON.parse(atob(payload));
            if (/^\d+$/.test(sub) && exp * 1000 > Date.now()) return 'dcrystal_sidebar_' + sub;
        } catch { /* Unreadable tokens must go through the server. */ }
        return null;
    }

    function cachedMenus(key) {
        if (!key) return null;
        try {
            const entry = JSON.parse(localStorage.getItem(key));
            const age = Date.now() - entry.cached_at;
            if (entry.version === 1 && key === 'dcrystal_sidebar_' + entry.user_id &&
                age >= 0 && age < ttl && Array.isArray(entry.sidebar_menus)) return entry;
        } catch { /* Missing or invalid cache. */ }
        return null;
    }

    function display(menus, timestamp) {
        const signature = JSON.stringify(menus);
        if (signature !== rendered) {
            const scroll = container.scrollTop;
            renderSidebar(menus);
            container.scrollTop = scroll;
            rendered = signature;
        }
        expiresAt = timestamp + ttl;
    }

    function clearDisplay() {
        version++;
        rendered = undefined;
        expiresAt = lastCheck = 0;
        container.replaceChildren();
        window.rbacPermissions = [];
    }

    window.clearSidebarCache = function () {
        const key = activeKey || cacheKey(localStorage.getItem('access_token'));
        clearDisplay();
        if (key) localStorage.removeItem(key);
        localStorage.removeItem('rbac_perms');
    };

    window.reloadSidebar = async function () {
        const token = localStorage.getItem('access_token');
        const key = cacheKey(token);
        if (activeKey !== undefined && activeKey !== key) clearDisplay();
        activeKey = key;
        if (!token) return clearDisplay();
        const request = ++version;
        const revision = menuRevision;
        const current = () => request === version && token === localStorage.getItem('access_token');
        lastCheck = Date.now();
        const entry = cachedMenus(key);
        if (entry) display(entry.sidebar_menus, entry.cached_at);
        else if (rendered !== undefined && (!key || expiresAt <= Date.now())) {
            container.replaceChildren();
            rendered = undefined;
        }
        try {
            const response = await fetch('/api/auth/me/menus', {
                headers: { Authorization: 'Bearer ' + token }, cache: 'no-store'
            });
            if (!current()) return;
            if (response.status === 401 || response.status === 403) return window.clearSidebarCache();
            if (!response.ok) throw new Error('Unable to load menu');
            const data = await response.json();
            if (!current()) return;
            const menus = data.sidebar_menus ?? data.menus;
            if (!Array.isArray(menus) || !Array.isArray(data.permissions)) throw new Error('Invalid menu response');
            const now = Date.now();
            if (revision === menuRevision) display(menus, now);
            window.rbacPermissions = data.permissions;
            try {
                localStorage.setItem('rbac_perms', JSON.stringify(data.permissions));
                if (key && revision === menuRevision) localStorage.setItem(key, JSON.stringify({
                    version: 1, user_id: key.slice('dcrystal_sidebar_'.length),
                    cached_at: now, sidebar_menus: menus
                }));
            } catch { /* Storage quota must not prevent live rendering. */ }
            document.dispatchEvent(new CustomEvent('rbacLoaded'));
        } catch (error) {
            if (!current() || (rendered !== undefined && expiresAt > Date.now())) return;
            container.replaceChildren();
            rendered = undefined;
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'text-[10px] text-red-500 px-1';
            retry.textContent = 'Retry menu';
            retry.addEventListener('click', window.reloadSidebar);
            container.append(retry);
        }
    };

    function refreshIfDue() {
        if (!document.hidden && Date.now() - lastCheck >= 60000) window.reloadSidebar();
    }
    document.addEventListener('DOMContentLoaded', window.reloadSidebar);
    window.addEventListener('focus', refreshIfDue);
    document.addEventListener('visibilitychange', refreshIfDue);
    window.addEventListener('storage', event => {
        if (event.key === 'access_token' || event.key === null) {
            clearDisplay();
            window.reloadSidebar();
        } else if (activeKey && event.key === activeKey) {
            if (activeKey !== cacheKey(localStorage.getItem('access_token'))) return clearDisplay();
            const entry = cachedMenus(activeKey);
            if (!entry) return clearDisplay();
            // A changed selection from another tab supersedes pending menu requests.
            if (JSON.stringify(entry.sidebar_menus) !== rendered) menuRevision++;
            display(entry.sidebar_menus, entry.cached_at);
        }
    });
})();

function renderSidebar(menus) {
    const container = document.getElementById('dynamicSidebarMenu');
    if (!container) return;
    const fragment = document.createDocumentFragment();
    function appendMenu(menu) {
        if (!menu || typeof menu !== "object") return;
        if (typeof menu.url === 'string' && /^\/(?![\/\\])/.test(menu.url) && !/[\x00-\x1f]/.test(menu.url) && menu.url !== '/settings' && menu.url !== '/report-menu') {
            const path = menu.url.split(/[?#]/)[0].replace(/\/$/, '') || '/';
            const active = window.location.pathname === path;
            const link = document.createElement('a');
            link.className = `p-2 rounded transition-colors relative group ${active ? 'bg-primary/10 text-primary' : 'text-gray-400 hover:text-primary'}`;
            link.href = menu.url;
            link.title = menu.title;
            link.setAttribute('aria-label', menu.title);
            if (active) link.setAttribute('aria-current', 'page');
            const icon = document.createElement('span');
            icon.className = 'material-symbols-outlined';
            icon.setAttribute('aria-hidden', 'true');
            icon.textContent = menu.icon || 'article';
            link.append(icon);
            fragment.append(link);
        }
        if (Array.isArray(menu.children)) menu.children.forEach(appendMenu);
    }
    (menus || []).forEach(appendMenu);
    container.replaceChildren(fragment);
}

window.hasPermission = function (permission) {
    const permissions = window.rbacPermissions || JSON.parse(localStorage.getItem('rbac_perms') || '[]');
    return permissions.includes('ADMIN') || permissions.includes(permission);
};
