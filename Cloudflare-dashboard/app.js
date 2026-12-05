const monthInput = document.querySelector('#month');
const rows = document.querySelector('#rows');
const total = document.querySelector('#total');
const period = document.querySelector('#period');
const count = document.querySelector('#count');

function currentMonth() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
}

function money(cents, currency = 'USD') {
  return new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(cents / 100);
}

function safeText(value) {
  const node = document.createElement('span');
  node.textContent = value ?? '';
  return node.innerHTML;
}

function render(data, month) {
  total.textContent = money(data.monthly_total_cents ?? 0, data.currency || 'USD');
  period.textContent = `Expenses in ${new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${month}-01T00:00:00Z`))}`;
  const transactions = data.transactions || [];
  count.textContent = `${transactions.length} ${transactions.length === 1 ? 'transaction' : 'transactions'}`;
  if (!transactions.length) {
    rows.innerHTML = '<tr><td colspan="4" class="state">No transactions for this month.</td></tr>';
    return;
  }
  rows.innerHTML = transactions.map((transaction) => {
    const isIncome = transaction.transaction_type === 'income';
    const amount = `${isIncome ? '+' : '−'}${money(transaction.amount_cents, data.currency || 'USD')}`;
    return `<tr><td><div class="merchant">${safeText(transaction.name)}</div><span class="type-pill">${safeText(transaction.transaction_type || 'expense')}</span></td><td>${safeText(transaction.transaction_date)}</td><td class="${transaction.category ? '' : 'category-empty'}">${safeText(transaction.category || 'Uncategorized')}</td><td class="amount ${isIncome ? 'income' : ''}">${safeText(amount)}</td></tr>`;
  }).join('');
}

async function loadMonth(month) {
  total.textContent = '—';
  rows.innerHTML = '<tr><td colspan="4" class="state">Loading transactions…</td></tr>';
  try {
    const response = await fetch(`/api/transactions?month=${encodeURIComponent(month)}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error(`Request failed (${response.status})`);
    render(await response.json(), month);
  } catch (error) {
    total.textContent = 'Unavailable';
    period.textContent = error.message;
    count.textContent = 'Could not load transactions';
    rows.innerHTML = '<tr><td colspan="4" class="state">Could not load transactions. Try again later.</td></tr>';
  }
}

monthInput.value = currentMonth();
monthInput.addEventListener('change', () => loadMonth(monthInput.value || currentMonth()));
loadMonth(monthInput.value);
