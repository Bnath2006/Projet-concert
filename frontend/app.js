const API_BASE = '/api';
const CART_KEY = 'encore-cart';
const USER_KEY = 'encore-profile';
const TOKEN_KEY = 'encore-token';
const TICKET_POLL_INTERVAL_MS = 1000;
const TICKET_POLL_ATTEMPTS = 30;
const root = document.querySelector('#app');

function readStorage(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    return value ? JSON.parse(value) : fallback;
  } catch {
    return fallback;
  }
}

const state = {
  cart: readStorage(CART_KEY, []),
  user: readStorage(USER_KEY, null),
  token: readStorage(TOKEN_KEY, null),
  concerts: [],
  concertPage: 1,
  hasMoreConcerts: false,
  loadingMoreConcerts: false,
  concertLoadError: '',
};

if (!state.token) {
  state.user = null;
  localStorage.removeItem(USER_KEY);
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[character]);
}

function formatPrice(value) {
  const amount = Number(value);
  return Number.isFinite(amount)
    ? new Intl.NumberFormat('fr-FR', { style: 'currency', currency: 'EUR' }).format(amount)
    : 'Prix indisponible';
}

function formatDate(value, options = {}) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'Date à confirmer';
  return new Intl.DateTimeFormat('fr-FR', {
    dateStyle: 'long',
    timeStyle: 'short',
    ...options,
  }).format(date);
}

function saveCart() {
  localStorage.setItem(CART_KEY, JSON.stringify(state.cart));
  updateHeader();
}

function updateHeader() {
  const count = state.cart.reduce((total, item) => total + item.quantity, 0);
  document.querySelector('#cart-count').textContent = String(count);
  const accountLink = document.querySelector('#account-link');
  accountLink.href = state.user ? '#/compte' : '#/connexion';
  accountLink.textContent = state.user ? state.user.name.split(' ')[0] : 'Se connecter';
}

function clearSession() {
  state.token = null;
  state.user = null;
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
  updateHeader();
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        Accept: 'application/json',
        ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    });
  } catch {
    throw new Error('Impossible de joindre le serveur. Vérifiez que l’API est démarrée.');
  }

  const body = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && state.token) clearSession();
    const detail = body && (body.detail ?? body.message);
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg).filter(Boolean).join(' ')
      : detail;
    throw new Error(message || `La requête a échoué (HTTP ${response.status}).`);
  }
  return body;
}

function errorNotice(message) {
  return `<div class="notice notice-error" role="alert">${escapeHtml(message)}</div>`;
}

function loading(message = 'Chargement en cours…') {
  root.innerHTML = `<div class="loading" role="status"><span class="spinner"></span>${escapeHtml(message)}</div>`;
}

function emptyState(title, message, action = '') {
  return `<div class="empty-state"><span class="empty-icon" aria-hidden="true">♪</span><h2>${escapeHtml(title)}</h2><p>${escapeHtml(message)}</p>${action}</div>`;
}

function pageShell(content, className = '') {
  return `<section class="page-shell ${className}">${content}</section>`;
}

function renderHome() {
  loading('On cherche les prochains concerts…');
  request('/events/?page=1&limit=50')
    .then((concerts) => {
      state.concerts = concerts;
      state.concertPage = 1;
      state.hasMoreConcerts = concerts.length === 50;
      root.innerHTML = `
        <section class="hero">
          <div class="hero-copy">
            <span class="eyebrow"><span class="live-dot"></span> LA MUSIQUE, EN VRAI</span>
            <h1>La prochaine grande soirée <em>commence ici.</em></h1>
            <p>Les concerts qui font vibrer. Les billets pour y être.</p>
            <a class="button button-dark" href="#concerts" data-action="scroll-concerts">Trouver mon concert <span aria-hidden="true">↓</span></a>
          </div>
          <div class="hero-art" aria-hidden="true">
            <div class="hero-sun"></div><div class="hero-record"><span>ENCORE<br><small>LIVE MUSIC</small></span></div>
            <span class="hero-sticker">VIVE<br>LE LIVE !</span>
          </div>
          <div class="hero-foot"><span>01 — LA SÉLECTION</span><span>FAITES DE LA PLACE AUX SOUVENIRS</span></div>
        </section>
        <section class="section-wrap concert-section" id="concerts">
          <div class="section-heading">
            <div><span class="eyebrow">À L’AFFICHE</span><h2>Les prochains <em>rendez-vous</em></h2></div>
            <label class="search-field"><span aria-hidden="true">⌕</span><span class="sr-only">Rechercher un concert ou une ville</span><input id="concert-search" type="search" placeholder="Concert, ville…"></label>
          </div>
          <div id="concert-results">${concertGrid(concerts)}</div>
        </section>
        <section class="manifesto"><span class="eyebrow">LA VIE EST PLUS BELLE EN LIVE</span><p>Un son. Une foule. <em>Un souvenir qui reste.</em></p></section>`;
      document.querySelector('#concert-search').addEventListener('input', (event) => {
        renderConcertResults(event.target.value.trim());
      });
      renderConcertResults();
    })
    .catch((error) => {
      root.innerHTML = `${errorNotice(error.message)}${emptyState('Les concerts sont momentanément indisponibles', 'Réessayez dans quelques instants.', '<button class="button button-dark" data-action="home">Réessayer</button>')}`;
    });
}

function renderConcertResults(query = '') {
  const normalizedQuery = query.toLocaleLowerCase('fr-FR');
  const filtered = state.concerts.filter((concert) =>
    `${concert.name} ${concert.location || ''} ${concert.description || ''}`
      .toLocaleLowerCase('fr-FR').includes(normalizedQuery));
  const results = document.querySelector('#concert-results');
  if (!results) return;
  results.innerHTML = `${concertGrid(filtered, normalizedQuery)}
    ${!normalizedQuery && state.hasMoreConcerts ? `<div class="load-more-row"><button class="button button-outline" data-action="load-more" ${state.loadingMoreConcerts ? 'disabled' : ''}>${state.loadingMoreConcerts ? 'Chargement…' : 'Voir plus de concerts'}</button></div>` : ''}
    ${state.concertLoadError ? errorNotice(state.concertLoadError) : ''}`;
}

async function loadMoreConcerts() {
  if (state.loadingMoreConcerts) return;
  state.loadingMoreConcerts = true;
  state.concertLoadError = '';
  renderConcertResults(document.querySelector('#concert-search')?.value.trim() || '');
  try {
    const nextPage = state.concertPage + 1;
    const concerts = await request(`/events/?page=${nextPage}&limit=50`);
    state.concerts.push(...concerts);
    state.concertPage = nextPage;
    state.hasMoreConcerts = concerts.length === 50;
  } catch (error) {
    state.concertLoadError = error.message;
  } finally {
    state.loadingMoreConcerts = false;
    renderConcertResults(document.querySelector('#concert-search')?.value.trim() || '');
  }
}

function concertGrid(concerts, query = '') {
  if (!concerts.length) {
    return emptyState(
      query ? 'Aucun résultat pour cette recherche' : 'Pas encore de concerts à afficher',
      query ? 'Essayez un autre nom ou une autre ville.' : 'Revenez bientôt pour découvrir les prochains événements.',
    );
  }
  const palettes = ['coral', 'blue', 'lime', 'lilac'];
  return `<div class="concert-grid">${concerts.map((concert, index) => {
    const date = new Date(concert.event_date);
    const day = Number.isNaN(date.getTime()) ? '—' : new Intl.DateTimeFormat('fr-FR', { day: '2-digit' }).format(date);
    const month = Number.isNaN(date.getTime()) ? 'À VENIR' : new Intl.DateTimeFormat('fr-FR', { month: 'short' }).format(date).replace('.', '').toUpperCase();
    return `
      <article class="concert-card">
        <a class="concert-art art-${palettes[index % palettes.length]}" href="#/concerts/${encodeURIComponent(concert.id)}" aria-label="Voir ${escapeHtml(concert.name)}">
          <span class="art-orbit"></span><span class="art-letter" aria-hidden="true">${escapeHtml((concert.name || '♪').slice(0, 1).toUpperCase())}</span>
          <span class="art-tag">LIVE · ${escapeHtml(concert.status || 'Événement')}</span>
        </a>
        <div class="card-content"><div class="date-chip"><strong>${day}</strong><span>${month}</span></div>
          <div class="card-copy"><h3><a href="#/concerts/${encodeURIComponent(concert.id)}">${escapeHtml(concert.name)}</a></h3>
            <p>${escapeHtml(concert.location || 'Lieu à confirmer')}</p>
            <span>${escapeHtml(formatDate(concert.event_date, { dateStyle: undefined, timeStyle: 'short' }))}</span>
          </div><a class="card-arrow" href="#/concerts/${encodeURIComponent(concert.id)}" aria-label="Voir le concert">↗</a>
        </div>
      </article>`;
  }).join('')}</div>`;
}

async function renderConcert(id) {
  loading('Chargement du concert…');
  try {
    const [concert, tickets] = await Promise.all([
      request(`/events/${encodeURIComponent(id)}`),
      request(`/tickets/?event_id=${encodeURIComponent(id)}&limit=100`),
    ]);
    root.innerHTML = pageShell(`
      <a class="back-link" href="#/">← Tous les concerts</a>
      <section class="detail-hero">
        <div class="detail-art" aria-hidden="true"><div class="detail-record"></div><span>ENCORE<br>LIVE</span></div>
        <div class="detail-copy"><span class="eyebrow"><span class="live-dot"></span>${escapeHtml(concert.status || 'ÉVÉNEMENT')}</span>
          <h1>${escapeHtml(concert.name)}</h1>
          <p class="detail-meta"><span aria-hidden="true">◷</span>${escapeHtml(formatDate(concert.event_date))}</p>
          <p class="detail-meta"><span aria-hidden="true">⌖</span>${escapeHtml(concert.location || 'Lieu à confirmer')}</p>
          ${concert.description ? `<p class="detail-description">${escapeHtml(concert.description)}</p>` : ''}
        </div>
      </section>
      <section class="ticket-section"><div class="section-heading"><div><span class="eyebrow">CHOISISSEZ VOTRE PLACE</span><h2>Billets <em>disponibles</em></h2></div></div>
        <div id="ticket-message"></div>
        ${tickets.length ? `<div class="ticket-list">${tickets.map((ticket) => {
          const available = Math.max(0, ticket.quantity_total - ticket.quantity_sold);
          return `<article class="ticket-row"><div><h3>${escapeHtml(ticket.name)}</h3><p>${available ? `${available} billet${available > 1 ? 's' : ''} disponible${available > 1 ? 's' : ''}` : 'Complet'}</p></div>
            <strong>${escapeHtml(formatPrice(ticket.price))}</strong>
            <button class="button button-dark" data-action="add-ticket" data-ticket="${escapeHtml(ticket.id)}" ${available ? '' : 'disabled'}>${available ? 'Ajouter au panier' : 'Épuisé'}</button>
          </article>`;
        }).join('')}</div>` : emptyState('Aucun billet disponible pour le moment', 'Les informations de billetterie n’ont pas encore été publiées.')}
      </section>`);

    root.querySelectorAll('[data-action="add-ticket"]').forEach((button) => {
      button.addEventListener('click', () => {
        const ticket = tickets.find((item) => String(item.id) === button.dataset.ticket);
        if (!ticket) return;
        const available = Math.max(0, ticket.quantity_total - ticket.quantity_sold);
        const current = state.cart.find((item) => item.ticketId === String(ticket.id));
        if (!available || (current && current.quantity >= current.available)) return;
        if (current) current.quantity += 1;
        else state.cart.push({
          ticketId: String(ticket.id),
          eventId: String(concert.id),
          eventName: concert.name,
          eventDate: concert.event_date,
          location: concert.location,
          name: ticket.name,
          price: ticket.price,
          available,
          quantity: 1,
        });
        saveCart();
        document.querySelector('#ticket-message').innerHTML = `<div class="notice notice-success" role="status">${escapeHtml(ticket.name)} ajouté au panier. <a href="#/panier">Voir le panier →</a></div>`;
      });
    });
  } catch (error) {
    root.innerHTML = pageShell(`${errorNotice(error.message)}<a class="button button-dark" href="#/">Retour aux concerts</a>`);
  }
}

function cartTotals() {
  const count = state.cart.reduce((total, item) => total + item.quantity, 0);
  const total = state.cart.reduce((sum, item) => sum + Number(item.price) * item.quantity, 0);
  return { count, total };
}

function renderCart() {
  const { count, total } = cartTotals();
  if (!state.cart.length) {
    root.innerHTML = pageShell(`<div class="page-intro"><span class="eyebrow">VOTRE SÉLECTION</span><h1>Le panier <em>des bons moments.</em></h1></div>
      ${emptyState('Votre panier est encore silencieux', 'Repérez un concert qui vous plaît et ajoutez vos billets.', '<a class="button button-dark" href="#/">Découvrir les concerts</a>')}`);
    return;
  }
  root.innerHTML = pageShell(`
    <div class="page-intro"><span class="eyebrow">VOTRE SÉLECTION</span><h1>Le panier <em>des bons moments.</em></h1></div>
    <div class="cart-layout"><div class="cart-items">${state.cart.map((item) => `
      <article class="cart-item"><div class="cart-item-main"><div class="cart-mini-art" aria-hidden="true">♫</div><div>
        <h2>${escapeHtml(item.eventName)}</h2><p>${escapeHtml(item.name)} · ${escapeHtml(formatDate(item.eventDate))}</p><span>${escapeHtml(item.location || 'Lieu à confirmer')}</span>
      </div></div>
      <label class="quantity-field">Quantité<input type="number" min="1" max="${Math.min(item.available, 10000)}" value="${item.quantity}" data-quantity="${escapeHtml(item.ticketId)}"></label>
      <strong>${escapeHtml(formatPrice(Number(item.price) * item.quantity))}</strong>
      <button class="remove-button" data-remove="${escapeHtml(item.ticketId)}">Retirer</button></article>`).join('')}</div>
      <aside class="order-summary"><span class="eyebrow">RÉCAPITULATIF</span><h2>Votre commande</h2>
        <div class="summary-line"><span>${count} billet(s)</span><strong>${escapeHtml(formatPrice(total))}</strong></div>
        <div class="summary-line"><span>Frais de service</span><span>Non précisés</span></div>
        <div class="summary-total"><span>Total estimé</span><strong>${escapeHtml(formatPrice(total))}</strong></div>
        ${state.user ? '<a class="button button-dark button-full" href="#/panier/confirmation">Continuer</a>' : '<a class="button button-dark button-full" href="#/connexion?retour=%2Fpanier%2Fconfirmation">Se connecter pour continuer</a>'}
        <p class="summary-note">Aucun paiement n’est effectué depuis cette page.</p>
      </aside></div>`);

  root.querySelectorAll('[data-quantity]').forEach((input) => {
    input.addEventListener('change', () => {
      const item = state.cart.find((line) => line.ticketId === input.dataset.quantity);
      if (!item) return;
      item.quantity = Math.max(1, Math.min(Number(input.value) || 1, item.available, 10000));
      saveCart();
      renderCart();
    });
  });
  root.querySelectorAll('[data-remove]').forEach((button) => {
    button.addEventListener('click', () => {
      state.cart = state.cart.filter((item) => item.ticketId !== button.dataset.remove);
      saveCart();
      renderCart();
    });
  });
}

function renderAuth(mode) {
  const params = new URLSearchParams(location.hash.split('?')[1] || '');
  const returnTo = params.get('retour') || '/compte';
  const isRegister = mode === 'register';
  root.innerHTML = pageShell(`
    <section class="auth-card"><a class="back-link" href="#/">← Retour à l’accueil</a>
      <span class="eyebrow">${isRegister ? 'REJOIGNEZ LE LIVE' : 'RAVI DE VOUS REVOIR'}</span>
      <h1>${isRegister ? 'Un compte, et ' : 'Content de '}<em>${isRegister ? 'c’est parti.' : 'vous revoir.'}</em></h1>
      <p class="auth-subtitle">${isRegister ? 'Créez un compte pour envoyer vos commandes.' : 'Connectez-vous pour retrouver votre compte et vos commandes.'}</p>
      <form id="auth-form" class="form-stack">
        ${isRegister ? '<label>Nom complet<input name="name" autocomplete="name" required maxlength="150"></label>' : ''}
        <label>Adresse e-mail<input name="email" type="email" autocomplete="email" required maxlength="255"></label>
        <label>Mot de passe<input name="password" type="password" autocomplete="${isRegister ? 'new-password' : 'current-password'}" required minlength="${isRegister ? 8 : 1}" maxlength="128"><small>${isRegister ? '8 caractères minimum.' : 'Saisissez le mot de passe associé à votre compte.'}</small></label>
        <div id="form-error"></div>
        <button class="button button-dark button-full" type="submit">${isRegister ? 'Créer mon compte' : 'Se connecter'}</button>
      </form>
      <p class="auth-switch">${isRegister ? 'Vous avez déjà un compte ?' : 'Pas encore de compte ?'} <a href="#/${isRegister ? 'connexion' : 'inscription'}">${isRegister ? 'Se connecter' : 'Créer un compte'}</a></p>
      <p class="summary-note">Une session JWT sécurisée est créée à la connexion et expire au bout de 30 minutes.</p>
    </section>`, 'auth-shell');
  root.querySelector('#auth-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button[type="submit"]');
    const formData = new FormData(form);
    const payload = Object.fromEntries(formData.entries());
    button.disabled = true;
    button.textContent = 'Un instant…';
    document.querySelector('#form-error').innerHTML = '';
    try {
      const session = await request(isRegister ? '/users/register' : '/users/login', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      state.user = session.user;
      state.token = session.access_token;
      localStorage.setItem(USER_KEY, JSON.stringify(session.user));
      localStorage.setItem(TOKEN_KEY, JSON.stringify(session.access_token));
      updateHeader();
      location.hash = `#${returnTo.startsWith('/') ? returnTo : '/compte'}`;
    } catch (error) {
      document.querySelector('#form-error').innerHTML = errorNotice(error.message);
      button.disabled = false;
      button.textContent = isRegister ? 'Créer mon compte' : 'Se connecter';
    }
  });
}

async function renderCheckout() {
  if (!state.user || !state.token) {
    location.hash = '#/connexion?retour=%2Fpanier%2Fconfirmation';
    return;
  }
  if (!state.cart.length) {
    location.hash = '#/panier';
    return;
  }
  const { total } = cartTotals();
  root.innerHTML = pageShell(`
    <a class="back-link" href="#/panier">← Modifier le panier</a>
    <div class="page-intro"><span class="eyebrow">DERNIÈRE ÉTAPE</span><h1>Vérifiez votre <em>sélection.</em></h1></div>
    <section class="checkout-card"><div class="notice notice-info">Le paiement est simulé : aucun paiement bancaire réel n’est traité.</div>
      <div class="checkout-user"><span>Commande pour</span><strong>${escapeHtml(state.user.name)}</strong><span>${escapeHtml(state.user.email)}</span></div>
      ${state.cart.map((item) => `<div class="summary-line"><span>${item.quantity} × ${escapeHtml(item.name)} <small>— ${escapeHtml(item.eventName)}</small></span><strong>${escapeHtml(formatPrice(Number(item.price) * item.quantity))}</strong></div>`).join('')}
      <div class="summary-total"><span>Total estimé</span><strong>${escapeHtml(formatPrice(total))}</strong></div>
      <div id="checkout-error"></div>
      <button id="submit-order" class="button button-dark button-full">Confirmer et envoyer la commande</button>
      <p class="summary-note">Cette action envoie la commande et réserve le stock, mais ne constitue pas un paiement.</p>
    </section>`, 'narrow-shell');
  root.querySelector('#submit-order').addEventListener('click', async (event) => {
    const button = event.currentTarget; // devient null après un await
    if (!confirm('Confirmer l’envoi de cette commande ? Le stock sera mis à jour. Aucun paiement ne sera effectué.')) return;
    button.disabled = true;
    button.textContent = 'Envoi en cours…';
    document.querySelector('#checkout-error').innerHTML = '';
    try {
      const order = await request('/orders/', {
        method: 'POST',
        body: JSON.stringify({
          items: state.cart.map((item) => ({ ticket_id: item.ticketId, quantity: item.quantity })),
        }),
      });
      state.cart = [];
      saveCart();
      location.hash = `#/commandes/${encodeURIComponent(order.id)}`;
    } catch (error) {
      document.querySelector('#checkout-error').innerHTML = errorNotice(error.message);
      button.disabled = false;
      button.textContent = 'Confirmer et envoyer la commande';
    }
  });
}

async function renderOrder(id) {
  loading('Vérification de la commande…');
  if (!state.user || !state.token) {
    root.innerHTML = pageShell(`${errorNotice('Connectez-vous au compte utilisé pour retrouver cette commande.')}<a class="button button-dark" href="#/connexion">Se connecter</a>`);
    return;
  }
  try {
    const order = await request(`/orders/${encodeURIComponent(id)}`);
    renderOrderCard(order);
  } catch (error) {
    root.innerHTML = pageShell(`${errorNotice(error.message)}<a class="button button-dark" href="#/">Retour aux concerts</a>`);
  }
}

function renderOrderCard(order) {
  const orderId = String(order.id);
  root.innerHTML = pageShell(`<section class="confirmation-card">
    <div class="confirmation-icon" aria-hidden="true">✓</div><span class="eyebrow">COMMANDE ENREGISTRÉE</span>
    <h1>Merci, c’est <em>envoyé.</em></h1>
    <p>Le serveur a créé la commande <strong>#${escapeHtml(order.id)}</strong>. Son statut est <strong id="order-status">${escapeHtml(order.status)}</strong>.</p>
    <div class="confirmation-total"><span>Total enregistré par l’API</span><strong>${escapeHtml(formatPrice(order.total))}</strong></div>
    <p class="summary-note">Le paiement est simulé : le bouton marque la commande payée et lance la génération du billet, sans transaction bancaire.</p>
    <div id="ticket-status" class="ticket-status" role="status" aria-live="polite"></div>
    ${order.status === 'pending' ? '<p class="summary-note">Sans paiement, la réservation expire et les billets sont remis en vente.</p><button id="pay-order" class="button button-dark button-full">Payer</button>' : ''}
    <a class="button button-dark button-full" href="#/compte">Voir mon compte</a>
  </section>`, 'narrow-shell');

  const payButton = root.querySelector('#pay-order');
  payButton?.addEventListener('click', () => payOrder(order, payButton));
  root.querySelector('[data-action="download-ticket"]')?.addEventListener('click', (event) => {
    downloadTicket(orderId, event.currentTarget);
  });
  if (order.status === 'expired') {
    root.querySelector('#ticket-status').innerHTML = errorNotice('Commande expirée : elle n’a pas été payée à temps et les billets ont été remis en vente.');
  } else if (!payButton) {
    checkOrderTicket(orderId);
  }
}

async function payOrder(order, button) {
  button.disabled = true;
  button.textContent = 'Paiement en cours…';
  const statusElement = root.querySelector('#ticket-status');
  statusElement.innerHTML = '<div class="notice notice-info">Envoi de la commande au générateur de billets…</div>';

  try {
    const result = await request(`/orders/${encodeURIComponent(order.id)}/pay`, {
      method: 'POST',
    });
    const updatedOrder = { ...order, ...result };
    const orderStatus = root.querySelector('#order-status');
    if (orderStatus) orderStatus.textContent = result.status || order.status;
    button.textContent = result.job_id ? 'Commande payée' : 'Réessayer';
    button.disabled = Boolean(result.job_id);
    await checkOrderTicket(order.id);
  } catch (error) {
    statusElement.innerHTML = errorNotice(error.message);
    button.disabled = false;
    button.textContent = 'Réessayer';
  }
}

async function fetchTicketStatus(orderId) {
  let response;
  try {
    response = await fetch(
      `${API_BASE}/orders/${encodeURIComponent(orderId)}/ticket`,
      {
        headers: {
          Accept: 'application/pdf, application/json',
          ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
        },
      },
    );
  } catch {
    throw new Error('Impossible de vérifier le statut du billet. Vérifiez la connexion à l’API.');
  }

  const contentType = response.headers.get('content-type') || '';
  if (response.ok && contentType.includes('application/pdf')) {
    await response.arrayBuffer();
    return { ready: true };
  }

  const body = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && state.token) clearSession();
    const detail = body && (body.detail ?? body.message);
    throw new Error(detail || `La vérification du billet a échoué (HTTP ${response.status}).`);
  }
  return { ready: false, ...(body || {}) };
}

async function downloadTicket(orderId, button) {
  button.disabled = true;
  try {
    const response = await fetch(
      `${API_BASE}/orders/${encodeURIComponent(orderId)}/ticket`,
      {
        headers: {
          Accept: 'application/pdf',
          ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
        },
      },
    );
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      if (response.status === 401 && state.token) clearSession();
      throw new Error(body?.detail || `Le téléchargement a échoué (HTTP ${response.status}).`);
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = `billet-commande-${orderId}.pdf`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (error) {
    const statusElement = root.querySelector('#ticket-status');
    if (statusElement) statusElement.innerHTML = errorNotice(error.message);
  } finally {
    button.disabled = false;
  }
}

async function checkOrderTicket(orderId) {
  const statusElement = root.querySelector('#ticket-status');
  if (!statusElement) return;

  for (let attempt = 0; attempt < TICKET_POLL_ATTEMPTS; attempt += 1) {
    if (!statusElement.isConnected) return;
    try {
      const result = await fetchTicketStatus(orderId);
      if (result.ready) {
        statusElement.innerHTML = `
          <div class="notice notice-success">Votre billet est prêt.</div>
          <button class="button button-dark button-full" data-action="download-ticket">Télécharger le billet (PDF)</button>`;
        statusElement.querySelector('[data-action="download-ticket"]')?.addEventListener('click', (event) => {
          downloadTicket(orderId, event.currentTarget);
        });
        return;
      }

      if (result.status === 'not_submitted') {
        statusElement.innerHTML = errorNotice('Le job de génération n’a pas été soumis. Vous pouvez réessayer.');
        const payButton = root.querySelector('#pay-order');
        if (payButton) {
          payButton.disabled = false;
          payButton.textContent = 'Réessayer';
        }
        return;
      }

      if (result.status === 'failed') {
        statusElement.innerHTML = errorNotice(
          `La génération du billet a échoué.${result.error_message ? ` ${escapeHtml(result.error_message)}` : ''}`,
        );
        return;
      }

      const message = result.status === 'processing'
        ? 'Votre billet est en cours de génération…'
        : 'Votre billet est en attente de génération…';
      statusElement.innerHTML = `<div class="notice notice-info">${message}</div>`;
    } catch (error) {
      statusElement.innerHTML = errorNotice(error.message);
      return;
    }

    if (attempt + 1 < TICKET_POLL_ATTEMPTS) {
      await new Promise((resolve) => setTimeout(resolve, TICKET_POLL_INTERVAL_MS));
    }
  }

  if (statusElement.isConnected) {
    statusElement.innerHTML = `
      <div class="notice notice-info">Le billet prend plus de temps que prévu. Vous pourrez vérifier à nouveau dans un instant.</div>
      <button class="button button-outline button-full" data-action="check-ticket" data-order="${escapeHtml(orderId)}">Vérifier le billet</button>`;
  }
}

async function renderAccount() {
  if (!state.user || !state.token) {
    location.hash = '#/connexion';
    return;
  }
  loading('Chargement de vos commandes…');
  try {
    const orders = await request('/orders/mine?limit=100');
    root.innerHTML = pageShell(`
      <div class="account-intro"><div><span class="eyebrow">VOTRE ESPACE</span><h1>Bonjour, <em>${escapeHtml(state.user.name.split(' ')[0])}.</em></h1><p>${escapeHtml(state.user.email)}</p></div>
        <button class="button button-outline" id="sign-out">Se déconnecter</button>
      </div>
      <div class="notice notice-info">Votre session est sécurisée par un jeton JWT expirant au bout de 30 minutes.</div>
      <section class="account-orders"><div class="section-heading"><div><span class="eyebrow">VOTRE ACTIVITÉ</span><h2>Mes <em>commandes</em></h2></div></div>
        ${orders.length ? `<div class="order-list">${orders.map((order) => `<article class="order-row"><div><span class="order-number">COMMANDE #${escapeHtml(order.id)}</span><p>${escapeHtml(formatDate(order.created_at))}</p><a class="order-detail-link" href="#/commandes/${encodeURIComponent(order.id)}">Voir la commande et le billet →</a></div><span class="status-pill">${escapeHtml(order.status)}</span><strong>${escapeHtml(formatPrice(order.total))}</strong></article>`).join('')}</div>` : emptyState('Aucune commande pour le moment', 'Vos commandes apparaîtront ici après leur envoi.', '<a class="text-link" href="#/">Explorer les concerts →</a>')}
      </section>`);
    root.querySelector('#sign-out').addEventListener('click', () => {
      clearSession();
      location.hash = '#/';
    });
  } catch (error) {
    root.innerHTML = pageShell(`${errorNotice(error.message)}<a class="button button-dark" href="#/">Retour aux concerts</a>`);
  }
}

async function route() {
  updateHeader();
  const routePath = decodeURIComponent(location.hash.slice(1).split('?')[0] || '/');
  if (routePath === '/' || routePath === '') return renderHome();
  if (routePath === '/panier') return renderCart();
  if (routePath === '/panier/confirmation') return renderCheckout();
  if (routePath === '/connexion') return renderAuth('login');
  if (routePath === '/inscription') return renderAuth('register');
  if (routePath === '/compte') return renderAccount();
  const concertMatch = routePath.match(/^\/concerts\/([^/]+)$/);
  if (concertMatch) return renderConcert(concertMatch[1]);
  const orderMatch = routePath.match(/^\/commandes\/([^/]+)$/);
  if (orderMatch) return renderOrder(orderMatch[1]);
  root.innerHTML = pageShell(`<div class="not-found"><span class="eyebrow">ERREUR 404</span><h1>Cette page a <em>raté le rappel.</em></h1><p>Le lien est peut-être ancien, ou cette page n’existe pas.</p><a class="button button-dark" href="#/">Retour aux concerts</a></div>`);
}

window.addEventListener('hashchange', route);
document.querySelector('#app').addEventListener('click', (event) => {
  if (event.target.closest('[data-action="home"]')) renderHome();
  if (event.target.closest('[data-action="load-more"]')) loadMoreConcerts();
  const ticketButton = event.target.closest('[data-action="check-ticket"]');
  if (ticketButton) checkOrderTicket(ticketButton.dataset.order);
  if (event.target.closest('[data-action="scroll-concerts"]')) {
    event.preventDefault();
    document.querySelector('#concerts')?.scrollIntoView({ behavior: 'smooth' });
  }
});
updateHeader();
route();
