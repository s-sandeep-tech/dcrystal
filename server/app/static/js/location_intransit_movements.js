(() => {
    let params = null;
    let controller = null;
    const modal = () => document.getElementById('stockMovementModal');

    function cancelRequest() {
        controller?.abort();
        controller = null;
    }

    window.closeStockMovementModal = () => {
        cancelRequest();
        params = null;
        if (modal()?.open) modal().close();
    };

    async function load(page = 1) {
        if (!params || !modal()?.open) return;
        cancelRequest();
        params.set('page', String(page));
        const current = new AbortController();
        controller = current;
        const content = document.getElementById('stockMovementContent');
        const summary = document.getElementById('stockMovementSummary');
        summary.innerHTML = '';
        content.innerHTML = '<div class="flex items-center justify-center gap-2 px-5 py-8 text-xs text-gray-500" role="status"><span class="size-4 shrink-0 rounded-full border-2 border-gray-200 border-t-primary animate-spin" aria-hidden="true"></span><span>Loading in-transit stock movements…</span></div>';
        const timeout = window.setTimeout(() => current.abort(), 30000);
        try {
            const response = await fetch(`/api/location-physical-stock-status/intransit-movements?${params}`, {
                headers: { Authorization: `Bearer ${localStorage.getItem('access_token')}` },
                signal: current.signal
            });
            const html = await response.text();
            if (controller !== current || !modal().open) return;
            if (current.signal.aborted) throw new Error('Request timed out');
            if (!response.ok && !response.headers.get('content-type')?.includes('text/html')) {
                throw new Error('Unable to load movements');
            }
            content.innerHTML = html;
            const loadedSummary = content.querySelector('[data-movement-summary]');
            summary.innerHTML = loadedSummary?.innerHTML || '';
            loadedSummary?.remove();
        } catch (error) {
            if (controller !== current || !modal().open) return;
            content.innerHTML = '<div class="px-5 py-8 text-center text-xs text-red-500" role="alert">Unable to load in-transit stock movements. <button type="button" data-movement-retry class="underline">Retry</button></div>';
        } finally {
            window.clearTimeout(timeout);
            if (controller === current) controller = null;
        }
    }

    window.openStockMovementModal = button => {
        cancelRequest();
        params = new URLSearchParams(appliedStockFilters);
        params.delete('sort_by');
        params.delete('sort_order');
        params.set('branch_id', button.dataset.branchId);
        params.set('search', '');
        document.getElementById('stockMovementSearch').value = '';
        document.getElementById('stockMovementBranch').textContent = button.dataset.location || '';
        if (!modal().open) modal().showModal();
        load(1);
    };

    document.addEventListener('DOMContentLoaded', () => {
        modal().addEventListener('close', () => {
            if (!modal().open) { cancelRequest(); params = null; }
        });
        modal().addEventListener('cancel', event => {
            event.preventDefault();
            window.closeStockMovementModal();
        });
        modal().addEventListener('click', event => {
            const page = event.target.closest('[data-movement-page]');
            if (page && !page.disabled) load(Number(page.dataset.movementPage));
            if (event.target.closest('[data-movement-retry]')) load(Number(params?.get('page') || 1));
        });
        document.getElementById('stockMovementSearchForm').addEventListener('submit', event => {
            event.preventDefault();
            if (!params) return;
            params.set('search', document.getElementById('stockMovementSearch').value.trim());
            load(1);
        });
    });
})();
