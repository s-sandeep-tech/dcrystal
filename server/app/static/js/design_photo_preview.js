(() => {
  const dialog = document.getElementById("design-photo-preview");
  if (!dialog) return;
  const find = selector => dialog.querySelector(selector);
  const button = action => find(`[data-action="${action}"]`);
  const viewport = find(".photo-scroll");
  const canvas = find(".photo-canvas");
  const message = find(".photo-message");
  let photos = [], index = 0, zoom = 100, angle = 0, image, opener;

  function parsePhoto(raw) {
    let url;
    try { url = new URL(raw); } catch { return null; }
    if (url.protocol !== "https:" || url.username || url.password) return null;
    const original = url.href;
    if (url.hostname === "drive.google.com") {
      const id = url.pathname.match(/\/file\/d\/([\w-]+)/)?.[1] || url.searchParams.get("id");
      if (id && /^[\w-]+$/.test(id)) {
        const query = new URLSearchParams({id, sz:"w2000"});
        const key = url.searchParams.get("resourcekey");
        if (key) query.set("resourcekey", key);
        return {original, src:"https://drive.google.com/thumbnail?" + query};
      }
    }
    return {original, src:original};
  }

  function fit() {
    const loaded = !!image?.naturalWidth;
    button("reset").textContent = zoom + "%";
    button("out").disabled = !loaded || zoom <= 25;
    button("in").disabled = !loaded || zoom >= 500;
    button("reset").disabled = button("rotate").disabled = !loaded;
    if (!loaded) return;
    const rotated = angle % 180 !== 0;
    const w = rotated ? image.naturalHeight : image.naturalWidth;
    const h = rotated ? image.naturalWidth : image.naturalHeight;
    const factor = Math.min(viewport.clientWidth / w, viewport.clientHeight / h) * zoom / 100;
    canvas.style.width = w * factor + "px";
    canvas.style.height = h * factor + "px";
    image.style.width = image.naturalWidth * factor + "px";
    image.style.height = image.naturalHeight * factor + "px";
    image.style.transform = `translate(-50%, -50%) rotate(${angle}deg)`;
    viewport.scrollLeft = (viewport.scrollWidth - viewport.clientWidth) / 2;
    viewport.scrollTop = (viewport.scrollHeight - viewport.clientHeight) / 2;
  }

  function clearImage() {
    if (image) {
      image.onload = image.onerror = null;
      image.removeAttribute("src");
      image = null;
    }
    canvas.replaceChildren();
    canvas.removeAttribute("style");
  }

  function show(next) {
    clearImage();
    index = (next + photos.length) % photos.length;
    zoom = 100;
    angle = 0;
    find("a").href = photos[index].original;
    find(".photo-index").textContent = `${index + 1} of ${photos.length}`;
    button("previous").hidden = button("next").hidden = photos.length === 1;
    message.textContent = "Loading photo…";
    fit();
    image = new Image();
    image.referrerPolicy = "no-referrer";
    image.alt = opener.dataset.designPhoto || "Design photo";
    image.onload = () => {
      message.textContent = "";
      canvas.replaceChildren(image);
      fit();
    };
    image.onerror = () => {
      message.textContent = "Preview unavailable. Use Open original to view the file or check access.";
    };
    image.src = photos[index].src;
  }

  function expand(active) {
    dialog.classList.toggle("expanded", active);
    const control = button("expand");
    control.title = active ? "Exit full screen" : "Full screen";
    control.setAttribute("aria-label", control.title);
    control.firstElementChild.textContent = active ? "fullscreen_exit" : "fullscreen";
  }

  document.addEventListener("click", event => {
    const link = event.target.closest("a[data-design-photo]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const urls = link.getAttribute("href").split(/(?:[,;]\s*|\s+)(?=https:\/\/)/i);
    photos = urls.map(parsePhoto).filter(Boolean);
    if (!photos.length) return;
    event.preventDefault();
    opener = link;
    find("#photo-description").textContent = link.dataset.designPhoto;
    dialog.showModal();
    button("close").focus();
    show(0);
  });

  function scale(step) {
    zoom = Math.min(500, Math.max(25, zoom + step));
    fit();
  }
  button("in").onclick = () => scale(25);
  button("out").onclick = () => scale(-25);
  button("rotate").onclick = () => { angle = (angle + 90) % 360; fit(); };
  button("reset").onclick = () => { zoom = 100; angle = 0; fit(); };
  button("previous").onclick = () => show(index - 1);
  button("next").onclick = () => show(index + 1);
  button("expand").onclick = () => expand(!dialog.classList.contains("expanded"));
  button("close").onclick = () => dialog.close();
  viewport.addEventListener("wheel", event => {
    if (!image?.naturalWidth || !event.deltaY || event.ctrlKey) return;
    event.preventDefault();
    scale(event.deltaY < 0 ? 25 : -25);
  }, {passive:false});
  dialog.onkeydown = event => {
    if (photos.length < 2) return;
    if (event.key === "ArrowLeft") show(index - 1);
    if (event.key === "ArrowRight") show(index + 1);
  };
  dialog.onclick = event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  };
  dialog.onclose = () => {
    clearImage();
    expand(false);
    opener?.focus({preventScroll:true});
    opener = null;
    photos = [];
  };
  new ResizeObserver(() => { if (dialog.open) fit(); }).observe(viewport);
})();
