(function () {
    let requestVersion = 0;

    // Read current server grants before showing shortcuts. Cached menus may belong
    // to a previous account or include a report whose access was revoked.
    window.reloadSidebar = async function () {
        const version = ++requestVersion;
        const container = document.getElementById('dynamicSidebarMenu');
        if (!container) return;
        const token = localStorage.getItem('access_token');
        if (!token) return;
        try {
            const response = await fetch('/api/auth/me/menus', {
                headers: { Authorization: `Bearer ${token}` }, cache: 'no-store'
            });
            if (version !== requestVersion) return;
            if (!response.ok) throw new Error('Unable to load menu');
            const data = await response.json();
            if (version !== requestVersion) return;
            window.rbacPermissions = data.permissions;
            localStorage.setItem('rbac_perms', JSON.stringify(data.permissions));
            renderSidebar(data.sidebar_menus ?? data.menus);
            document.dispatchEvent(new CustomEvent('rbacLoaded'));
        } catch (error) {
            if (version !== requestVersion) return;
            console.error('Error fetching sidebar:', error);
            container.replaceChildren();
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'text-[10px] text-red-500 px-1';
            retry.textContent = 'Retry menu';
            retry.addEventListener('click', window.reloadSidebar);
            container.append(retry);
        }
    };

    document.addEventListener('DOMContentLoaded', window.reloadSidebar);
    window.addEventListener('focus', window.reloadSidebar);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) window.reloadSidebar();
    });
})();

function renderSidebar(menus) {
    const container = document.getElementById('dynamicSidebarMenu');
    if (!container) return;
    const fragment = document.createDocumentFragment();
    function appendMenu(menu) {
        if (menu.url && menu.url.startsWith('/') && !menu.url.startsWith('//') && menu.url !== '/settings' && menu.url !== '/report-menu') {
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
        (menu.children || []).forEach(appendMenu);
    }
    (menus || []).forEach(appendMenu);
    container.replaceChildren(fragment);
}

window.hasPermission = function (permission) {
    const permissions = window.rbacPermissions || JSON.parse(localStorage.getItem('rbac_perms') || '[]');
    return permissions.includes('ADMIN') || permissions.includes(permission);
};
