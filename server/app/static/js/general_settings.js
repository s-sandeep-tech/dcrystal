document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('general-preferences-form');
    if (!form) return;
    const fields = document.getElementById('general-preferences-fields');
    const message = document.getElementById('general-preferences-message');
    const save = document.getElementById('general-save');
    const reset = document.getElementById('general-reset');
    const retry = document.getElementById('general-retry');
    const landing = document.getElementById('general-landing');
    const zoom = document.getElementById('general-zoom');
    let saved = {...window.userPreferences};
    let loaded = false;
    let busy = false;
    const radioValue = name => form.querySelector(`input[name="${name}"]:checked`)?.value;
    const read = () => ({appearance: radioValue('general_appearance'), table_density: radioValue('general_density'),
        landing_page: landing.value, default_zoom: Number(zoom.value)});
    const dirty = () => Object.entries(read()).some(([key, value]) => value !== saved[key]);
    function status(text, state = '') {
        message.textContent = text;
        message.dataset.state = state;
    }
    function controls() {
        fields.disabled = reset.disabled = busy || !loaded;
        save.disabled = busy || !loaded || !dirty();
        save.setAttribute('aria-busy', String(busy));
    }
    function selectRadio(name, value) {
        form.querySelectorAll(`input[name="${name}"]`).forEach(input => { input.checked = input.value === value; });
    }
    function populate(data) {
        saved = {...data.preferences};
        landing.replaceChildren(new Option('Dashboard', '/'));
        data.reports.forEach(report => landing.add(new Option(report.title, report.href)));
        selectRadio('general_appearance', saved.appearance);
        selectRadio('general_density', saved.table_density);
        landing.value = saved.landing_page;
        zoom.value = String(saved.default_zoom);
        window.applyUserPreferences(saved);
    }
    async function request(method = 'GET') {
        if (busy) return;
        busy = true;
        controls();
        retry.classList.add('hidden');
        status(method === 'GET' ? 'Loading preferences…' : 'Saving changes…');
        try {
            const token = localStorage.getItem('access_token');
            const headers = token ? {Authorization: `Bearer ${token}`} : {};
            const options = {method, headers, cache: 'no-store'};
            if (method === 'PUT') {
                headers['Content-Type'] = 'application/json';
                options.body = JSON.stringify(read());
            }
            const response = await fetch('/api/auth/me/general-preferences', options);
            if (!response.ok) throw new Error(response.status === 403 ? 'That start page is no longer available. Reload preferences and choose another.' : 'Unable to save or load preferences. Please retry.');
            populate(await response.json());
            loaded = true;
            status(method === 'GET' ? '' : method === 'DELETE' ? 'Defaults restored' : 'Saved', 'saved');
        } catch (error) {
            window.applyUserPreferences(saved);
            status(error.message, 'error');
            retry.classList.remove('hidden');
        } finally {
            busy = false;
            controls();
        }
    }
    fields.addEventListener('change', event => {
        if (event.target.name === 'general_appearance') {
            window.applyUserPreferences({...saved, appearance: radioValue('general_appearance')});
        }
        status(dirty() ? 'Unsaved changes' : '');
        controls();
    });
    // Leaving the tab discards an unsaved theme preview.
    document.querySelectorAll('.nav-tab:not(#nav-general)').forEach(link => link.addEventListener('click', () => {
        window.applyUserPreferences(saved);
        selectRadio('general_appearance', saved.appearance);
        if (loaded) { status(dirty() ? 'Unsaved changes' : ''); controls(); }
    }));
    form.addEventListener('submit', event => {event.preventDefault(); if (dirty()) request('PUT');});
    reset.addEventListener('click', () => request('DELETE'));
    retry.addEventListener('click', () => request());
    request();
});
