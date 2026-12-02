document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('general-preferences-form');
    if (!form) return;
    const fields = document.getElementById('general-preferences-fields');
    const message = document.getElementById('general-preferences-message');
    const save = document.getElementById('general-save');
    const reset = document.getElementById('general-reset');
    const retry = document.getElementById('general-retry');
    const appearance = document.getElementById('general-appearance');
    const density = document.getElementById('general-density');
    const landing = document.getElementById('general-landing');
    const zoom = document.getElementById('general-zoom');
    let saved = {...window.userPreferences};
    let loaded = false;
    let busy = false;
    const read = () => ({appearance: appearance.value, table_density: density.value,
        landing_page: landing.value, default_zoom: Number(zoom.value)});
    function populate(data) {
        saved = {...data.preferences};
        landing.replaceChildren(new Option('Dashboard', '/'));
        data.reports.forEach(report => landing.add(new Option(report.title, report.href)));
        appearance.value = saved.appearance;
        density.value = saved.table_density;
        landing.value = saved.landing_page;
        zoom.value = String(saved.default_zoom);
        window.applyUserPreferences(saved);
    }
    async function request(method = 'GET') {
        if (busy) return;
        busy = true;
        fields.disabled = save.disabled = reset.disabled = true;
        retry.classList.add('hidden');
        message.textContent = method === 'GET' ? 'Loading preferences…' : 'Saving preferences…';
        try {
            const token = localStorage.getItem('access_token');
            const headers = token ? {Authorization: `Bearer ${token}`} : {};
            const options = {method, headers, cache: 'no-store'};
            if (method === 'PUT') {
                headers['Content-Type'] = 'application/json';
                options.body = JSON.stringify(read());
            }
            const response = await fetch('/api/auth/me/general-preferences', options);
            if (!response.ok) throw new Error(response.status === 403 ? 'That landing page is no longer available. Reload preferences and choose another.' : 'Unable to save or load preferences. Please retry.');
            populate(await response.json());
            loaded = true;
            message.textContent = method === 'GET' ? 'Your saved preferences are ready.' : method === 'DELETE' ? 'Default preferences restored.' : 'Preferences saved for your account.';
        } catch (error) {
            window.applyUserPreferences(saved);
            message.textContent = error.message;
            retry.classList.remove('hidden');
        } finally {
            busy = false;
            fields.disabled = save.disabled = reset.disabled = !loaded;
        }
    }
    appearance.addEventListener('change', () => window.applyUserPreferences({...saved, appearance: appearance.value}));
    // Leaving the tab discards an unsaved theme preview.
    document.querySelectorAll('.nav-tab:not(#nav-general)').forEach(link => link.addEventListener('click', () => {
        window.applyUserPreferences(saved);
        appearance.value = saved.appearance;
    }));
    form.addEventListener('submit', event => {event.preventDefault(); request('PUT');});
    reset.addEventListener('click', () => request('DELETE'));
    retry.addEventListener('click', () => request());
    request();
});
