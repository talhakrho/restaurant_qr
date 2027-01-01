// Ortak yardımcılar: bildirim, onay penceresi, güvenli metin, hareketler.
function esc(value) {
    return String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function money(value) {
    return `${Number(value).toLocaleString('tr-TR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} TL`;
}

function toast(text, type = '') {
    let box = document.querySelector('.toasts');
    if (!box) {
        box = document.createElement('div');
        box.className = 'toasts';
        box.setAttribute('role', 'status');
        document.body.appendChild(box);
    }
    const item = document.createElement('div');
    item.className = `toast ${type}`;
    item.textContent = text;
    box.replaceChildren(item);
    setTimeout(() => leave(item), 4000);
}

// Onay (ya da input verilirse değer) ister. Vazgeçilirse null döner.
function ask({ title, text = '', ok = 'Onayla', input = null }) {
    return new Promise(resolve => {
        const dialog = document.createElement('dialog');
        dialog.innerHTML = `
            <form method="dialog">
                <h2>${esc(title)}</h2>
                <p class="muted">${esc(text)}</p>
                ${input ? `<input class="field" type="number" step="0.01" min="0" aria-label="${esc(input)}" placeholder="${esc(input)}">` : ''}
                <div class="row">
                    <button class="btn btn-line" value="no">Vazgeç</button>
                    <button class="btn btn-primary" value="yes">${esc(ok)}</button>
                </div>
            </form>`;
        // Enter tuşu ilk düğmeyi (Vazgeç) tetiklemesin.
        const field = dialog.querySelector('input');
        if (field) field.addEventListener('keydown', e => {
            if (e.key === 'Enter') { e.preventDefault(); dialog.close('yes'); }
        });
        dialog.addEventListener('close', () => {
            const yes = dialog.returnValue === 'yes';
            dialog.remove();
            resolve(yes ? (field ? field.value : true) : null);
        });
        document.body.appendChild(dialog);
        dialog.showModal();
    });
}

function beep(first, second) {
    try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(first, ctx.currentTime);
        osc.frequency.setValueAtTime(second, ctx.currentTime + 0.15);
        gain.gain.setValueAtTime(0.3, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.4);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.4);
    } catch (e) {
        console.log('Ses çalınamadı:', e);
    }
}

// Mutfak ve kasa ekranları giriş ister; oturum yoksa giriş sayfasına gider.
function toLogin(next) {
    location.replace(`/static/staff.html?next=${next}`);
}

async function requireStaff(next) {
    const res = await fetch('/api/staff/me');
    if (res.status === 401 || res.status === 403) return toLogin(next);
    const { role } = await res.json();
    if (role !== 'admin' && role !== next) toLogin(next);
}

function liveStatus(socket, el, next) {
    socket.addEventListener('close', e => { if (e.code === 4401) toLogin(next); });
    socket.addEventListener('open', () => { el.textContent = 'Canlı'; el.classList.add('on'); });
    socket.addEventListener('close', () => { el.textContent = 'Bağlantı koptu, sayfayı yenile'; el.classList.remove('on'); });
}

// --- HAREKETLER ---
const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

// Öğeyi küçülterek kaldırır. Aynı kimlikle hemen yeni kart açılabilsin diye id'leri baştan siler.
function leave(el) {
    if (!el) return Promise.resolve();
    el.removeAttribute('id');
    el.querySelectorAll('[id]').forEach(child => child.removeAttribute('id'));
    el.inert = true;
    el.classList.add('leaving');
    return new Promise(resolve => setTimeout(() => { el.remove(); resolve(); }, calm() ? 0 : 260));
}

function pop(el, scale = 1.35) {
    if (!calm()) el.animate([{ transform: 'scale(1)' }, { transform: `scale(${scale})` }, { transform: 'scale(1)' }], { duration: 320, easing: 'ease-out' });
}

// Sayıyı eski değerinden yenisine akıtır. Sekme arkadaysa doğrudan yazar.
function countTo(el, value, format = money) {
    const from = el.shown || 0;
    const target = Number(value);
    cancelAnimationFrame(el.frame);
    const write = number => { el.shown = number; el.textContent = format(number); };
    if (from === target || calm() || document.hidden) return write(target);
    const start = performance.now();
    const tick = now => {
        const t = Math.min(Math.max((now - start) / 550, 0), 1);
        write(t === 1 ? target : from + (target - from) * (1 - (1 - t) ** 3));
        if (t < 1) el.frame = requestAnimationFrame(tick);
    };
    el.frame = requestAnimationFrame(tick);
}

function dot(x, y, size, color) {
    const el = document.createElement('i');
    el.setAttribute('aria-hidden', 'true');
    el.style.cssText = `position:fixed;z-index:20;pointer-events:none;left:${x - size / 2}px;top:${y - size / 2}px;width:${size}px;height:${size}px;border-radius:50%;background:${color}`;
    document.body.appendChild(el);
    return el;
}

// Bir öğeden diğerine kavisle uçan nokta (sepete ekleme).
function flyTo(from, to, done) {
    if (calm()) return done();
    const a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
    const x = a.left + a.width / 2, y = a.top + a.height / 2;
    const dx = b.left + Math.min(b.width / 2, 90) - x, dy = b.top + b.height / 2 - y;
    const el = dot(x, y, 20, 'var(--saffron)');
    el.animate([
        { transform: 'translate(0, 0) scale(1)' },
        { transform: `translate(${dx * .35}px, ${Math.min(dy * .2, 0) - 60}px) scale(1.25)`, offset: .35 },
        { transform: `translate(${dx}px, ${dy}px) scale(.4)` }
    ], { duration: 520, easing: 'cubic-bezier(.45, 0, .7, 1)' });
    setTimeout(() => { el.remove(); done(); }, 510);
}

// Kutlama: öğenin ortasından saçılan taneler.
function burst(el) {
    if (calm() || document.hidden) return;
    const box = el.getBoundingClientRect();
    const colors = ['var(--saffron)', 'var(--accent)', 'var(--ok)'];
    for (let i = 0; i < 26; i++) {
        const seed = dot(box.left + box.width / 2, box.top + box.height / 2, 6 + Math.random() * 8, colors[i % 3]);
        const angle = Math.random() * Math.PI * 2, reach = 70 + Math.random() * 130;
        const x = Math.cos(angle) * reach, y = Math.sin(angle) * reach - 50;
        seed.animate([
            { transform: 'translate(0, 0) scale(1)', opacity: 1 },
            { transform: `translate(${x}px, ${y}px) scale(1)`, opacity: 1, offset: .55 },
            { transform: `translate(${x * 1.15}px, ${y + 130}px) scale(.3)`, opacity: 0 }
        ], { duration: 1200, easing: 'cubic-bezier(.16, 1, .3, 1)', fill: 'forwards' });
        setTimeout(() => seed.remove(), 1200);
    }
}
