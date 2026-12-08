import inspect

import json

import re

from datetime import date



from flask import request, render_template_string, url_for, redirect, flash, session, g, jsonify

from sqlalchemy import event

from sqlalchemy.orm import Session as _SASession



import change35 as prev



core, app, db = prev.core, prev.app, prev.db

login_required, admin_required = prev.login_required, prev.admin_required

VERSION = 'v36'

WRAPPED = {} # reported by /health-v36 so the deployment can be checked





def guarded(fn):

return login_required(admin_required(fn))





def patch(name, *pairs):

"""Re-compile prev.<name> with the given (old, new) text replacements."""

src = inspect.getsource(getattr(prev, name))

for old, new in pairs:

if old not in src:

raise RuntimeError('change36: patch target not found in %s: %r' % (name, old[:70]))

src = src.replace(old, new, 1)

exec(compile(src, prev.__file__, 'exec'), prev.__dict__)





def _f(value, default=0.0):

try:

return float(value) if value not in (None, '') else default

except (TypeError, ValueError):

return default





# ================================================================ 8 VAT: outside EU

OUTSIDE_EU = 'Outside EU (Section 3a(2) UStG)'

prev.OUTSIDE_EU = OUTSIDE_EU

prev.TEXTS['en']['outside'] = 'Not subject to German VAT pursuant to Section 3a(2) UStG (client established outside the EU).'

prev.TEXTS['fr']['outside'] = "Non soumis à la TVA allemande conformément à l'article 3a, paragraphe 2, de l'UStG (client établi en dehors de l'UE)."

prev.TEXTS['de']['outside'] = 'Nicht der deutschen Umsatzsteuer gemäß § 3a Abs. 2 UStG unterliegend (Auftraggeber mit Sitz außerhalb der EU).'





def _is_outside(t):

return bool(re.search(r'outside\s+(the\s+)?eu|\b3a\b', str(t or '').lower()))





_canonical, _exempt = prev.canonical_vat_treatment, prev.is_exempt

prev.canonical_vat_treatment = lambda t: OUTSIDE_EU if _is_outside(t) else _canonical(t)

prev.is_exempt = lambda t: _is_outside(t) or _exempt(t)

prev.VAT_CHOICES = prev.VAT_CHOICES + (OUTSIDE_EU,)

_opt = '<option>Other exemption</option>'

if _opt in str(core.MASTER_CONSOLIDATED): # client record select built by change35

core.MASTER_CONSOLIDATED = core.MASTER_CONSOLIDATED.replace(_opt, _opt + '<option>%s</option>' % OUTSIDE_EU, 1)





# ================================================================ 9 success fee row

prev.TEXTS['en']['success'] = 'Success fee'

prev.TEXTS['fr']['success'] = 'Honoraires de succès'

prev.TEXTS['de']['success'] = 'Erfolgshonorar'

_category = prev.line_category

prev.line_category = lambda lt, d='': 'success' if re.search(r'success|erfolg|succ[eè]s|réussite', str(lt or '').lower()) else _category(lt, d)



patch('build_invoice_document',

("for cat in ('time', 'monitoring', 'flat', 'costs'):", "for cat in ('time', 'monitoring', 'flat', 'success', 'costs'):"),

("label = data.get('vat_wording') or (", "label = (T['outside'] if treatment == OUTSIDE_EU else data.get('vat_wording')) or ("))





# ================================================================ 11 VAT: 0 % whatever path saves the draft

# Older layers recalculate with hard-coded lists ('Reverse charge', 'Other exemption') and the editor

# form posts the VAT rate it shows (19). This hook runs on every database flush, so an exempt draft can

# never be stored with a VAT rate or VAT amount, whichever page or layer saved it.

@event.listens_for(_SASession, 'before_flush')

def _exempt_drafts_have_no_vat_v36(session_, flush_context, instances):

for obj in list(session_.new) + list(session_.dirty):

if isinstance(obj, core.FeeNoteDraft) and obj.vat_treatment and prev.is_exempt(obj.vat_treatment):

if _f(obj.vat_rate):

obj.vat_rate = 0

if _f(obj.vat_amount):

obj.vat_amount = 0

if obj.net_total is not None and _f(obj.gross_total) != _f(obj.net_total):

obj.gross_total = obj.net_total





def _vat_guard(fn):

"""Before every recalculation: canonical treatment, line VAT 0 for exemptions, 19 % default for Standard."""

def wrapped(draft, *a, **k):

if draft is not None and draft.vat_treatment:

draft.vat_treatment = prev.canonical_vat_treatment(draft.vat_treatment)

if draft.vat_treatment == 'Standard VAT':

draft.vat_rate = draft.vat_rate if _f(draft.vat_rate) else 19

else:

draft.vat_rate = 0

for l in core.FeeNoteLine.query.filter_by(draft_id=draft.id).all():

l.vat_rate = 0

return fn(draft, *a, **k)

wrapped.__name__ = getattr(fn, '__name__', 'recalc')

return wrapped





for _n in ('recalculate_v5', 'recalculate', '_v18_recalc'):

if hasattr(core, _n):

setattr(core, _n, _vat_guard(getattr(core, _n)))





def _client_treatment(client):

if not client:

return ''

return client.vat_treatment or prev.facts('client', client.id).get('vat_treatment') or ''





_sync_master = getattr(core, '_v18_sync_master', None)

if _sync_master:

def _v18_sync_master_v36(d, force=False):

"""Invoice register editor: keep the language chosen on the draft and let the client's

exemption beat a stale 'Standard VAT' stored on the matter."""

language = d.language

_sync_master(d, force)

if language and not force:

d.language = language

if prev.canonical_vat_treatment(d.vat_treatment) == 'Standard VAT':

client_t = _client_treatment(db.session.get(core.Client, d.client_id))

if client_t and prev.is_exempt(client_t):

d.vat_treatment = prev.canonical_vat_treatment(client_t)

core._v18_sync_master = _v18_sync_master_v36





# ================================================================ 10/15/18 rates

def _top_rate():

"""Highest standard rate of an active timekeeper (= partner rate)."""

try:

if not hasattr(g, 'marsip_v36_top_rate'):

g.marsip_v36_top_rate = max([_f(u.default_hourly_rate) for u in core.User.query.filter_by(active=True).all()] or [0])

return g.marsip_v36_top_rate

except RuntimeError: # outside a request

return max([_f(u.default_hourly_rate) for u in core.User.query.filter_by(active=True).all()] or [0])





def applicable_rate_v36(user, client, matter):

"""1. special rate for this user and client (Admin > users), 2. matter rate, 3. client rate,

4. timekeeper's own rate. A timekeeper whose own rate is below the firm's top rate (associate)

is never billed above his own rate by a matter/client rate (associate stays 180)."""

try:

special = core.UserClientRateV11.query.filter_by(user_id=user.id, client_id=client.id).first() if (user and client) else None

if special is not None and _f(special.hourly_rate) > 0:

return _f(special.hourly_rate)

except Exception:

pass

own = _f(user.default_hourly_rate) if user else 0.0

shared = next((_f(r) for r in (getattr(matter, 'matter_hourly_rate', None), getattr(client, 'client_hourly_rate', None))

if _f(r) > 0), 0.0)

if not shared:

return own

if user is None or own <= 0:

return shared

if own < _top_rate():

return min(shared, own)

return shared





prev.applicable_rate = applicable_rate_v36



# Picker shows (and the draft uses) the hierarchy rate, also for entries recorded with an old rate.

patch('client_entries',

("if state in ('open', 'stale') and rate <= 0:", "if state in ('open', 'stale', 'draft'):"),

("note = (note + '; ' if note != 'unbilled' else '') + 'rate 0 on entry - hierarchy rate %.2f will be applied' % rate",

"note = note + ('; entry rate %.2f replaced by %.2f (client/matter rate rule)' % (float(t.applied_rate or 0), rate) "

"if abs(rate - float(t.applied_rate or 0)) > 0.005 else '')"))



patch('apply_draft_defaults',

# 13: client language beats the matter language (matters were saved with "English" by default)

("draft.language = language_name(chosen or (matter.language if matter and matter.language else None) or client.language)",

"draft.language = language_name(chosen or client.language or (matter.language if matter and matter.language else None))"),

# 11: a stale "Standard VAT" on the matter does not beat the client's reverse charge / exemption

("draft.vat_treatment = canonical_vat_treatment(treatment)",

"draft.vat_treatment = canonical_vat_treatment(treatment)\n"

" if draft.vat_treatment == 'Standard VAT':\n"

" draft.vat_treatment = canonical_vat_treatment(client.vat_treatment or cf.get('vat_treatment') or '')"),

# 5: engagement date stored as YYYY-MM-DD so the editor's date box shows it (and saving does not wipe it)

("draft.engagement_date = engagement",

"draft.engagement_date = parse_date(engagement).isoformat() if parse_date(engagement) else engagement"),

# 10/15/18: rate rule applied to every entry of the draft, not only to entries with rate 0

("if float(t.applied_rate or 0) <= 0:", "if True:"))



patch('invoice_new_v35',

("form['language'] = language_name(form.get('language') or (matter.language if matter and matter.language else None) or client.language)",

"form['language'] = language_name(form.get('language') or client.language or (matter.language if matter and matter.language else None))"))

app.view_functions['invoice_new'] = guarded(prev.invoice_new_v35)





# ================================================================ 12/14 added invoice lines (every add-line route)

def _line_user(form):

for key in ('employee_id', 'user_id', 'timekeeper_id', 'timekeeper'):

value = str(form.get(key) or '').strip()

if not value:

continue

if value.isdigit():

user = db.session.get(core.User, int(value))

else:

user = core.User.query.filter(db.func.lower(core.User.display_name) == value.split('|')[0].strip().lower()).first()

if user:

return user

return None





def _fix_new_lines(draft_id, before_id):

draft = db.session.get(core.FeeNoteDraft, draft_id)

if not draft:

return 0

lines = core.FeeNoteLine.query.filter(core.FeeNoteLine.draft_id == draft_id, core.FeeNoteLine.id > before_id).all()

if not lines:

return 0

client = db.session.get(core.Client, draft.client_id)

matter = db.session.get(core.Matter, draft.matter_id) if draft.matter_id else None

user = _line_user(request.form)

vat = 0 if prev.is_exempt(draft.vat_treatment) else (_f(draft.vat_rate) or 19)

form_rate, form_amount = _f(request.form.get('rate')), _f(request.form.get('amount'))

for line in lines:

if user and not (line.timekeeper or '').strip():

line.timekeeper = user.display_name

qty = _f(line.quantity)

if _f(line.rate) <= 0:

if form_rate > 0:

line.rate = form_rate

elif form_amount > 0 and prev.line_category(line.line_type, line.description) != 'time':

line.rate = round(form_amount / (qty or 1), 2)

else:

line.rate = applicable_rate_v36(user, client, matter)

if not line.amount_override:

line.amount = round(qty * _f(line.rate), 2)

line.vat_rate = vat

if line.source_timer_id: # update32 creates a time entry for lines added in the register editor

t = db.session.get(core.Timer, line.source_timer_id)

if t:

t.applied_rate = line.rate

t.amount = line.amount

prev.recalc(draft)

return len(lines)





def _wrap_line_add(endpoint):

old = app.view_functions[endpoint]



def wrapped(*args, **kwargs):

draft_id = kwargs.get('draft_id', args[0] if args else None)

before = db.session.query(db.func.max(core.FeeNoteLine.id)).scalar() or 0

response = old(*args, **kwargs)

try:

if _fix_new_lines(draft_id, before):

db.session.commit()

except Exception as exc:

db.session.rollback()

app.logger.exception('v36 added-line fix failed')

flash('Line added, but rate/timekeeper could not be completed: %s' % exc)

return response

wrapped.__name__ = endpoint + '_v36'

app.view_functions[endpoint] = guarded(wrapped)





def _wrap_header_save(endpoint):

"""Saving the header must not wipe the engagement-letter date (empty date box)."""

old = app.view_functions[endpoint]



def wrapped(*args, **kwargs):

draft_id = kwargs.get('draft_id', args[0] if args else None)

d = db.session.get(core.FeeNoteDraft, draft_id) if draft_id else None

engagement = d.engagement_date if d else None

response = old(*args, **kwargs)

try:

d = db.session.get(core.FeeNoteDraft, draft_id) if draft_id else None

if d and engagement and not (d.engagement_date or '').strip():

d.engagement_date = engagement

db.session.commit()

except Exception:

db.session.rollback()

app.logger.exception('v36 header engagement restore failed')

return response

wrapped.__name__ = endpoint + '_v36'

app.view_functions[endpoint] = guarded(wrapped)





WRAPPED['line_add'], WRAPPED['header'] = [], []

for _rule in list(app.url_map.iter_rules()):

if 'POST' not in (_rule.methods or ()) or 'draft_id' not in _rule.arguments or _rule.endpoint not in app.view_functions:

continue

if re.search(r'/lines?(/add)?$', _rule.rule) and _rule.endpoint not in WRAPPED['line_add']:

_wrap_line_add(_rule.endpoint)

WRAPPED['line_add'].append(_rule.endpoint)

elif _rule.rule.endswith('/header') and _rule.endpoint not in WRAPPED['header']:

_wrap_header_save(_rule.endpoint)

WRAPPED['header'].append(_rule.endpoint)





# ================================================================ 3 contacts by surname, 4 several contacts per matter

def _surname(c):

name = (getattr(c, 'display_name', '') or '').split('|')[0].strip()

parts = name.split()

return ((parts[-1] if parts else '').casefold(), name.casefold())





_alpha = getattr(core, 'alpha_contacts', None)

if _alpha:

core.alpha_contacts = lambda *a, **k: sorted(_alpha(*a, **k), key=_surname)





def matter_contact_ids(matter_id):

raw = prev.facts('matter', matter_id).get('linked_contact_ids') or []

return [int(x) for x in raw if str(x).isdigit()]





_contacts = getattr(core, 'contacts_for_context', None)

if _contacts:

def contacts_for_context_v36(client_id=None, matter_id=None):

rows = list(_contacts(client_id, matter_id))

if matter_id:

have = {c.id for c in rows}

for cid in matter_contact_ids(matter_id):

c = db.session.get(core.Contact, cid)

if c is not None and c.id not in have:

rows.append(c)

have.add(c.id)

return sorted(rows, key=_surname)

core.contacts_for_context = contacts_for_context_v36





# ================================================================ master data saves: rates / engagement follow the client

def _same(a, b):

return a is not None and b is not None and abs(_f(a) - _f(b)) < 0.005





_old_matter_save = app.view_functions['matter_fact_v7']





def matter_save_v36():

existing_id = request.form.get('id', type=int)

before_max = db.session.query(db.func.max(core.Matter.id)).scalar() or 0

response = _old_matter_save()

matter = db.session.get(core.Matter, existing_id) if existing_id else \

core.Matter.query.filter(core.Matter.id > before_max).order_by(core.Matter.id.desc()).first()

if not matter:

return response

try:

client = db.session.get(core.Client, matter.client_id)

posted = (request.form.get('hourly_rate') or '').strip()

# empty or equal to the client rate = "use the client rate" (an older layer stored a copy here,

# which then beat later changes of the client rate)

if matter.matter_hourly_rate is not None and (not posted or _same(matter.matter_hourly_rate, client.client_hourly_rate if client else None)):

matter.matter_hourly_rate = None

mf, cf = prev.facts('matter', matter.id), prev.facts('client', matter.client_id)

if mf.get('engagement_letter_date') and mf.get('engagement_letter_date') == cf.get('engagement_letter_date'):

core.save_fact('matter', matter.id, {'engagement_letter_date': ''}) # follows the client date

if request.form.get('extra_contacts_v36'):

ids = [int(x) for x in request.form.getlist('extra_contact_ids') if str(x).isdigit()]

primary = matter.primary_contact_id

core.save_fact('matter', matter.id, {'linked_contact_ids': ([primary] if primary else []) + [i for i in ids if i != primary]})

db.session.commit()

except Exception as exc:

db.session.rollback()

app.logger.exception('v36 matter post-save failed')

flash('Matter saved, but rate/contacts defaults failed: %s' % exc)

return response





app.view_functions['matter_fact_v7'] = guarded(matter_save_v36)



_old_client_save = app.view_functions['client_fact_v7']





def client_save_v36():

cid = request.form.get('id', type=int)

old = db.session.get(core.Client, cid) if cid else None

old_rate = old.client_hourly_rate if old else None

old_eng = prev.facts('client', cid).get('engagement_letter_date', '') if cid else ''

response = _old_client_save()

if not old:

return response

try:

client = db.session.get(core.Client, cid)

changed = 0

if old_rate is not None and not _same(old_rate, client.client_hourly_rate):

for m in core.Matter.query.filter_by(client_id=cid).all():

if _same(m.matter_hourly_rate, old_rate):

m.matter_hourly_rate = None

changed += 1

new_eng = prev.facts('client', cid).get('engagement_letter_date', '')

if old_eng and new_eng != old_eng:

for m in core.Matter.query.filter_by(client_id=cid).all():

if prev.facts('matter', m.id).get('engagement_letter_date') == old_eng:

core.save_fact('matter', m.id, {'engagement_letter_date': ''})

db.session.commit()

if changed:

flash('%d matter(s) that carried the old client rate now use the new client rate.' % changed)

except Exception as exc:

db.session.rollback()

app.logger.exception('v36 client post-save failed')

flash('Client saved, but matter rates were not updated: %s' % exc)

return response





app.view_functions['client_fact_v7'] = guarded(client_save_v36)





# ================================================================ 17 restore entries (Billing Control)

def _issued_numbers_v36(timer_id):

"""Numbers of really issued invoices containing the entry; removes links that point to

cancelled, re-opened or deleted invoices (they blocked 'Restore unbilled')."""

numbers = []

for link in core.TimerInvoiceLinkV18.query.filter_by(timer_id=timer_id).all():

d = db.session.get(core.FeeNoteDraft, link.draft_id) if link.draft_id else None

if d is None and link.invoice_number:

d = core.FeeNoteDraft.query.filter_by(invoice_number=link.invoice_number).first()

if d is not None and d.status == 'Issued':

if d.invoice_number and d.invoice_number not in numbers:

numbers.append(d.invoice_number)

else:

db.session.delete(link)

for line in core.FeeNoteLine.query.filter_by(source_timer_id=timer_id).all():

d = db.session.get(core.FeeNoteDraft, line.draft_id)

if d and d.status == 'Issued' and d.invoice_number and d.invoice_number not in numbers:

numbers.append(d.invoice_number)

db.session.flush()

return numbers





_old_entry_action = app.view_functions.get('billing_entry_action_v18')

if _old_entry_action and hasattr(core, 'TimerInvoiceLinkV18'):

def billing_entry_action_v36(timer_id):

if request.form.get('action') == 'unbill':

numbers = _issued_numbers_v36(timer_id)

if numbers:

db.session.rollback()

flash('Entry #%s is on issued invoice %s. Open Admin > Invoice register > Edit/reconcile for that invoice and use '

'"Cancel and release entries": the entry then returns to Unbilled by itself.' % (timer_id, ', '.join(numbers)))

return redirect(request.referrer or url_for('billing_control_v18'))

db.session.commit()

return _old_entry_action(timer_id=timer_id)

app.view_functions['billing_entry_action_v18'] = guarded(billing_entry_action_v36)





# ================================================================ 13 language, 16 unbilled filter, 6 drafts (new-invoice page)

_old_client_payload = prev._client_payload





def _client_payload_v36():

out = _old_client_payload()

for d in core.FeeNoteDraft.query.filter_by(status='Draft').order_by(core.FeeNoteDraft.id).all():

if str(d.client_id) in out:

out[str(d.client_id)].setdefault('drafts', []).append(d.id)

for c in core.Client.query.all():

if str(c.id) not in out:

continue

overrides = ['%s%s: %.2f' % ((m.reference + ' ') if m.reference else '', m.name, _f(m.matter_hourly_rate))

for m in core.Matter.query.filter_by(client_id=c.id).all()

if _f(m.matter_hourly_rate) > 0 and not _same(m.matter_hourly_rate, c.client_hourly_rate)]

out[str(c.id)]['matter_rates'] = overrides

return out





prev._client_payload = _client_payload_v36



_page = prev.NEW_INVOICE_PAGE

for old, new in (

("client.addEventListener('change',()=>{matter.value='';load();});",

"client.addEventListener('change',()=>{matter.value='';setLang();load();});"),

('e=>`<tr style=', 'e=>`<tr data-state="${e.state}" style='),

("+esc(c.engagement_date||'-')+'</b>'+(c.missing.length?",

"+esc(c.engagement_date||'-')+'</b>'"

"+(c.matter_rates&&c.matter_rates.length?'<br><span style=\"color:#b00\">Matter rate used instead of the client rate: '+esc(c.matter_rates.join(', '))+' &ndash; change it under Clients (top menu).</span>':'')"

"+(c.drafts&&c.drafts.length?'<br><span style=\"color:#b00\">Open draft(s) of this client: '+c.drafts.map(x=>'<a href=\"/invoices/'+x+'\">#'+x+'</a>').join(', ')+' &ndash; continue there instead of creating a new one.</span>':'')"

"+(c.missing.length?"),

('<h2 style="margin-top:14px">Time entries of this client</h2>',

'<h2 style="margin-top:14px">Time entries of this client</h2>'

'<label style="max-width:420px">Show<select id="statefilter"><option value="">All entries</option>'

'<option value="unbilled">Unbilled only (ticks every entry not charged yet)</option></select></label>'),

('if(client.value)load();',

# language box = client language, unless the user picked one himself (older scripts set it to the

# matter language, which is "English" by default, so this runs after them)

'function setLang(){setTimeout(()=>{if(lang.dataset.manual)return;const k=P.clients[client.value]||{};if(k.language)lang.value=k.language;},0);}'

'lang.addEventListener("change",ev=>{if(ev.isTrusted)lang.dataset.manual="1";});'

'matter.addEventListener("change",setLang);'

'const sf=document.getElementById("statefilter");'

'function applyFilter(){const u=sf.value==="unbilled";tbl.querySelectorAll("tr[data-state]").forEach(tr=>{'

'const s=tr.dataset.state,open=s==="open"||s==="stale",ok=!u||open||s==="draft";tr.style.display=ok?"":"none";'

'const cb=tr.querySelector("input[name=timer_ids]");if(cb&&u)cb.checked=open;});totals();}'

'sf.addEventListener("change",applyFilter);'

'new MutationObserver(()=>{if(sf.value)applyFilter();}).observe(tbl,{childList:true});'

'tbl.addEventListener("change",ev=>{if(ev.target.id==="all")tbl.querySelectorAll("tr[data-state]").forEach(tr=>{'

'if(tr.style.display==="none"){const cb=tr.querySelector("input[name=timer_ids]");if(cb)cb.checked=false;}});totals();});'

'if(client.value){setLang();load();}'),

):

if old not in _page:

raise RuntimeError('change36: new-invoice page target not found: %r' % old[:60])

_page = _page.replace(old, new, 1)

prev.NEW_INVOICE_PAGE = _page





# ================================================================ 1 client list, 6 draft list

CLIENTS_PAGE = '''{% extends "base.html" %}{% block content %}<h1>Clients</h1>

<p class="muted">Client no. = ClientId from the workbook (clients created in the application show their internal number #).

A matter rate is used instead of the client rate for that matter only; "Use client rate" removes it.</p>

<section class="card"><div class="table-scroll"><table>

<tr><th>Client no.</th><th>Name</th><th>Language</th><th>VAT treatment</th><th>Payment terms</th><th>Client rate</th><th>Engagement letter</th><th>Matters (no. | name | own rate)</th></tr>

{% for r in rows %}<tr><td style="white-space:nowrap">{{r.no}}</td><td>{{r.name}}</td><td>{{r.language}}</td><td>{{r.vat}}</td><td>{{r.terms}}</td><td>{{r.rate}}</td><td>{{r.engagement}}</td>

<td>{% for m in r.matters %}<div>{{m.ref}} | {{m.name}}{% if m.rate %} | <b style="color:#b00">{{m.rate}}</b>{% endif %}</div>{% endfor %}

{% if r.overrides %}<form method="post" action="{{url_for('clients_inherit_rate_v36', client_id=r.id)}}" onsubmit="return confirm('All matters of {{r.name|e}} will use the client rate {{r.rate}}. Continue?')"><button class="secondary">Use client rate for all matters</button></form>{% endif %}</td></tr>{% endfor %}

</table></div></section>{% endblock %}'''



DRAFTS_PAGE = '''{% extends "base.html" %}{% block content %}<h1>Open fee note drafts</h1>

<p class="muted">Every draft is kept until it is issued or cancelled. Open it to continue; nothing is lost when you leave the editor without issuing.</p>

<section class="card"><div class="table-scroll"><table>

<tr><th>Draft</th><th>Client</th><th>Matter</th><th>Date</th><th>Net</th><th></th></tr>

{% for d in rows %}<tr><td>#{{d.id}}</td><td>{{d.client_name}}</td><td>{{d.matter_text}}</td><td>{{d.document_date}}</td><td>{{d.net_total}} {{d.currency}}</td>

<td><a class="button" href="{{url_for('edit_fee_note', draft_id=d.id)}}">Open</a></td></tr>

{% else %}<tr><td colspan="6">No open drafts.</td></tr>{% endfor %}</table></div></section>{% endblock %}'''





def _client_no(c):

ext = str(c.external_id or '').strip()

return ext if ext and not ext.upper().startswith('USR-') else '#%s' % c.id





@app.get('/clients-v36')

@login_required

@admin_required

def clients_v36():

rows = []

for c in core.Client.query.order_by(db.func.lower(core.Client.name)).all():

cf = prev.facts('client', c.id)

matters = core.Matter.query.filter_by(client_id=c.id).order_by(core.Matter.reference, core.Matter.id).all()

mrows = [{'ref': m.reference or '', 'name': m.name,

'rate': ('%.2f' % _f(m.matter_hourly_rate)) if _f(m.matter_hourly_rate) > 0 and not _same(m.matter_hourly_rate, c.client_hourly_rate) else ''}

for m in matters]

treatment = _client_treatment(c)

rows.append({'id': c.id, 'no': _client_no(c), 'name': c.name, 'language': prev.language_name(c.language),

'vat': prev.canonical_vat_treatment(treatment) if treatment else '-', 'terms': c.payment_terms or cf.get('payment_terms') or '',

'rate': ('%.2f' % _f(c.client_hourly_rate)) if c.client_hourly_rate is not None else '',

'engagement': prev.fmt_date(cf.get('engagement_letter_date'), 'fr'), 'matters': mrows,

'overrides': any(m['rate'] for m in mrows) and c.client_hourly_rate is not None})

return render_template_string(CLIENTS_PAGE, rows=rows)





@app.post('/clients-v36/<int:client_id>/inherit-rate')

@login_required

@admin_required

def clients_inherit_rate_v36(client_id):

count = 0

for m in core.Matter.query.filter_by(client_id=client_id).all():

if m.matter_hourly_rate is not None:

m.matter_hourly_rate = None

count += 1

db.session.commit()

flash('%d matter(s) now use the client rate. Open drafts: use "Re-apply client/matter data and rate hierarchy" in the draft.' % count)

return redirect(url_for('clients_v36'))





@app.get('/drafts-v36')

@login_required

@admin_required

def drafts_v36():

rows = core.FeeNoteDraft.query.filter_by(status='Draft').order_by(core.FeeNoteDraft.id.desc()).all()

return render_template_string(DRAFTS_PAGE, rows=rows)





# ================================================================ 2 friendly "Forbidden"

FORBIDDEN_PAGE = '''{% extends "base.html" %}{% block content %}<h1>Administrator login needed</h1><section class="card">

<p>You are signed in as <b>{{session.name or "-"}}</b>{% if session.role %} (role: {{session.role}}){% endif %}.

Invoices, clients and administration can only be opened with an <b>administrator</b> account.</p>

<p><a class="button" href="{{url_for('logout')}}">Log out and sign in with the administrator account</a>

&nbsp; <a href="{{url_for('timer')}}">Back to time recording</a></p></section>{% endblock %}'''





@app.errorhandler(403)

def forbidden_v36(_):

return render_template_string(FORBIDDEN_PAGE), 403





# ================================================================ scripts injected into pages

# Contacts: every contact drop-down sorted by surname (also after it is reloaded by another script).

SORT_JS = r'''<script id="marsip-v36-sort">(function(){

function key(t){const n=String(t).split("|")[0].trim().split(/\s+/);return (n[n.length-1]+" "+n.join(" ")).toLowerCase();}

function sortSel(s){const o=[...s.options],head=o.filter(x=>!x.value),rest=o.filter(x=>x.value),sorted=[...rest].sort((a,b)=>key(a.text).localeCompare(key(b.text)));

if(sorted.every((x,i)=>x===rest[i]))return;const keep=s.value;head.concat(sorted).forEach(x=>s.appendChild(x));s.value=keep;}

window.marsipSortContacts=sortSel;

document.querySelectorAll('select[name=contact_id],#contact-record,#matter-contact,#contact').forEach(s=>{sortSel(s);new MutationObserver(()=>sortSel(s)).observe(s,{childList:true});});})();</script>'''



# Top menu: only where an "Admin" link exists (= administrator account); copies the look of the "Invoices" link.

NAV_JS = '''<script>(function(){const as=[...document.querySelectorAll("a")],find=t=>as.find(a=>a.textContent.trim().toLowerCase()===t);

const inv=find("invoices"),adm=find("admin");if(!inv||!adm||document.getElementById("marsip-v36-navClients"))return;

const unit=inv.parentElement.tagName==="LI"?inv.parentElement:inv;let ref=unit;

[["Clients","/clients-v36"],["Drafts","/drafts-v36"]].forEach(([t,h])=>{const c=unit.cloneNode(true),a=c.tagName==="A"?c:c.querySelector("a");

a.textContent=t;a.href=h;a.removeAttribute("aria-current");a.classList.remove("active");a.id="marsip-v36-nav"+t;ref.after(c);ref=c;});})();</script>'''



# Matter record (Admin > data management): engagement date of the client, rate hint, several contacts.

MASTER_JS = r'''<script id="marsip-v36-master">(function(){const E=%s,L=%s,R=%s;

const rec=document.getElementById("matter-record");if(!rec)return;const form=rec.closest("form");if(!form)return;

const cl=form.querySelector("[name=client_id]"),ct=form.querySelector("[name=contact_id]"),eng=form.querySelector("[name=engagement_letter_date]"),rate=form.querySelector("[name=hourly_rate]");

function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}

function fillEng(){if(!eng||!cl)return;const d=E[cl.value]||"";if(!eng.value&&d)eng.value=d;}

function rateHint(){if(!rate||!cl)return;const r=R[cl.value];rate.placeholder=r?("client rate "+r):"timekeeper rate";

let h=document.getElementById("marsip-v36-ratehint");if(!h){h=document.createElement("small");h.id="marsip-v36-ratehint";h.style.display="block";(rate.closest("label")||rate).appendChild(h);}

h.textContent="Empty or equal to the client rate = the client rate is used (also after it changes).";}

let ms=null;

if(ct&&ct.closest("label")){const w=document.createElement("label");

w.innerHTML='Further contacts of this matter <small>(Ctrl/Cmd + click to select several)</small><select multiple size="4" name="extra_contact_ids" id="matter-contacts-v36"></select><input type="hidden" name="extra_contacts_v36" value="1">';

ct.closest("label").after(w);ms=w.querySelector("select");}

async function loadExtra(){if(!ms||!cl)return;const cid=cl.value;if(!cid){ms.innerHTML="";return;}

try{const d=await(await fetch("/api/contacts-context?client_id="+cid)).json(),sel=(L[rec.value]||[]).map(String),prim=ct?ct.value:"";

ms.innerHTML=d.filter(x=>String(x.id)!==prim).map(x=>`<option value="${x.id}" ${sel.includes(String(x.id))?"selected":""}>${esc(x.display_name)}${x.email?" | "+esc(x.email):""}</option>`).join("");

if(window.marsipSortContacts)window.marsipSortContacts(ms);}catch(e){}}

function refresh(){setTimeout(()=>{fillEng();rateHint();loadExtra();},0);}

rec.addEventListener("change",refresh);if(cl)cl.addEventListener("change",refresh);if(ct)ct.addEventListener("change",loadExtra);refresh();})();</script>'''



# Invoice editors: one Preview / one Issue, unsaved-changes guard, VAT and add-line defaults.

EDITOR_JS = r'''<script id="marsip-v36-editor">(function(){const X=%s;

const inFrame=window.self!==window.top,m=document.getElementById("marsip-v35-buttons"),main=document.querySelector("main")||document.body,own=el=>m&&m.contains(el);

main.querySelectorAll("form,a,button[formaction]").forEach(el=>{if(own(el))return;const u=el.getAttribute("action")||el.getAttribute("href")||el.getAttribute("formaction")||"";if(/\/issue\b|download|\.docx|preview/i.test(u))el.style.display="none";});

const dirty=new Set();

main.querySelectorAll("form").forEach(f=>{if(own(f))return;const mark=e=>{if(e.isTrusted)dirty.add(f);};f.addEventListener("input",mark);f.addEventListener("change",mark);

f.addEventListener("submit",e=>{const others=[...dirty].filter(x=>x!==f);if(others.length&&!confirm("Another part of this page has changes that are not saved yet and will be lost. Continue?")){e.preventDefault();return;}dirty.clear();window.marsipLeaving=true;});});

window.marsipDirty=()=>dirty.size>0;

function dirtyAny(){return dirty.size>0||[...document.querySelectorAll("iframe")].some(fr=>{try{return !!(fr.contentWindow.marsipDirty&&fr.contentWindow.marsipDirty());}catch(e){return false;}});}

window.addEventListener("beforeunload",e=>{if(!window.marsipLeaving&&dirtyAny()){e.preventDefault();e.returnValue="";}});

if(m){if(inFrame){m.style.display="none";}else{

const a=m.querySelector("a.button"),issue=[...m.querySelectorAll("form")].find(f=>/\/issue/.test(f.getAttribute("action")||"")),b=issue&&issue.querySelector("button");

if(a){a.textContent="1. Preview Word (check only: no number, nothing changes)";a.addEventListener("click",e=>{if(dirtyAny()&&!confirm("Some changes are not saved yet: the preview shows the last saved state. Continue?"))e.preventDefault();});}

if(b){const again=/Regenerate/.test(b.textContent);b.textContent=again?"Download the issued invoice again":"2. Issue final invoice (assigns the number and downloads Word)";

issue.addEventListener("submit",e=>{if(dirtyAny()&&!confirm("Some changes are not saved yet. Issue anyway?")){e.preventDefault();return;}

if(!again&&!confirm("Issue this invoice now? It receives the next invoice number and its time entries are marked as invoiced."))e.preventDefault();});}

const n=m.querySelector("p.muted");if(n)n.innerHTML='Use <b>1. Preview</b> as often as needed, then <b>2. Issue</b> once. Save each part (header / lines) first. A draft is never lost: all open drafts are listed under <a href="/drafts-v36">Drafts</a> in the top menu.';}}

const vt=document.querySelector("select[name=vat_treatment]"),vr=document.querySelector("[name=vat_rate]"),vw=document.querySelector("[name=vat_wording]");

if(vt&&![...vt.options].some(o=>(o.value||o.text)===X.outside))vt.add(new Option(X.outside,X.outside));

if(vt&&X.treatment===X.outside)vt.value=X.outside;

function vatFix(){if(!vt)return;const t=vt.value||"";if(/reverse|exempt|exon|autoliq|befrei|steuerschuld|outside\s+eu|\b3a\b/i.test(t)){if(vr)vr.value="0";}

if(t===X.outside&&vw)vw.value=X.outside_text;}

vatFix();if(vt)vt.addEventListener("change",()=>setTimeout(vatFix,0));

const en=document.querySelector("[name=engagement_date]");if(en&&!en.value&&X.engagement)en.value=X.engagement;

document.querySelectorAll("form").forEach(f=>{if(!/\/lines?(\/add)?$/.test(f.getAttribute("action")||""))return;

const emp=f.querySelector("[name=employee_id]"),tk=f.querySelector("input[name=timekeeper]");let rate=f.querySelector("[name=rate]");

if(!rate){const l=document.createElement("label");l.innerHTML='Rate<input type="number" step="0.01" min="0" name="rate">';

const q=f.querySelector("[name=quantity]"),ql=q&&q.closest("label"),btn=f.querySelector("button");if(ql)ql.after(l);else if(btn)btn.before(l);else f.appendChild(l);rate=l.querySelector("input");}

const setRate=()=>{if(rate.dataset.manual)return;const r=(emp&&emp.value&&X.rates[emp.value]!=null)?X.rates[emp.value]:X.default_rate;if(r)rate.value=Number(r).toFixed(2);};

rate.addEventListener("input",e=>{if(e.isTrusted)rate.dataset.manual="1";});if(!Number(rate.value))setRate();

if(emp)emp.addEventListener("change",()=>{setRate();if(tk&&emp.value&&emp.selectedOptions[0])tk.value=emp.selectedOptions[0].text.split("|")[0].trim();});

const lv=f.querySelector("[name=vat_rate]");if(lv)lv.value=X.vat_rate;});

})();</script>'''



BILLING_CONTROL_JS = '''<script>(function(){document.querySelectorAll("label").forEach(l=>{const s=l.querySelector("select[name=billing]");

if(s&&l.firstChild&&l.firstChild.nodeType===3)l.firstChild.textContent="Billing state ";});})();</script>'''



EDITOR_ENDPOINTS = ('edit_fee_note', 'edit_fee_note_original_v4', 'invoice_control_edit_v18')





def _editor_payload(draft):

client = db.session.get(core.Client, draft.client_id)

matter = db.session.get(core.Matter, draft.matter_id) if draft.matter_id else None

exempt = prev.is_exempt(draft.vat_treatment)

engagement = draft.engagement_date or (prev.facts('matter', matter.id).get('engagement_letter_date') if matter else '') \

or (prev.facts('client', client.id).get('engagement_letter_date') if client else '')

parsed = prev.parse_date(engagement)

return {'rates': {str(u.id): applicable_rate_v36(u, client, matter) for u in core.User.query.filter_by(active=True).all()},

'default_rate': applicable_rate_v36(None, client, matter),

'vat_rate': 0 if exempt else (_f(draft.vat_rate) or 19),

'treatment': prev.canonical_vat_treatment(draft.vat_treatment) if draft.vat_treatment else '',

'outside': OUTSIDE_EU, 'outside_text': prev.TEXTS[prev.lang_code(draft.language)]['outside'],

'engagement': parsed.isoformat() if parsed else ''}





def _json(obj):

return json.dumps(obj).replace('<', '\\u003c')





@app.after_request

def pages_v36(response):

ctype = response.headers.get('Content-Type', '')

if response.status_code == 403 and response.get_data() == b'Forbidden': # plain 403 from admin_required

response.set_data(render_template_string(FORBIDDEN_PAGE))

response.headers['Content-Type'] = 'text/html; charset=utf-8'

response.headers['Content-Length'] = len(response.get_data())

return response

if response.status_code != 200 or 'text/html' not in ctype or response.direct_passthrough:

return response

html = response.get_data(as_text=True)

if '</body>' not in html or 'marsip-v36-sort' in html:

return response

extra = NAV_JS

try:

if session.get('role') == 'Administrator':

extra += SORT_JS

if request.endpoint == 'master_v4':

clients = core.Client.query.all()

extra += MASTER_JS % (_json({str(c.id): prev.facts('client', c.id).get('engagement_letter_date', '') for c in clients}),

_json({str(m.id): matter_contact_ids(m.id) for m in core.Matter.query.all()}),

_json({str(c.id): ('%.2f' % _f(c.client_hourly_rate)) if c.client_hourly_rate is not None else '' for c in clients}))

elif request.endpoint == 'billing_control_v18':

extra += BILLING_CONTROL_JS

elif request.endpoint in EDITOR_ENDPOINTS and request.view_args and request.view_args.get('draft_id'):

draft = db.session.get(core.FeeNoteDraft, request.view_args['draft_id'])

if draft:

extra += EDITOR_JS % _json(_editor_payload(draft))

except Exception:

app.logger.exception('v36 page scripts failed')

response.set_data(html.replace('</body>', extra + '</body>', 1))

response.headers['Content-Length'] = len(response.get_data())

return response





@app.get('/health-v36')

def health_v36():

return jsonify({'layer': VERSION, 'wrapped': WRAPPED,

'invoice_new': prev.invoice_new_v35.__code__.co_filename.rsplit('/', 1)[-1],

'issue': app.view_functions['issue_fee_note'].__name__})






On Mon, Dec 7, 2026 at 6:24 AM Abhiroop Basak <abhiroopbasak.tech@gmail.com> wrote:

import inspect
import re

from flask import request, render_template_string, url_for

import change35 as prev

core, app, db = prev.core, prev.app, prev.db
login_required, admin_required = prev.login_required, prev.admin_required
VERSION = 'v36'


def patch(name, *pairs):
    """Re-compile prev.<name> with the given (old, new) text replacements."""
    src = inspect.getsource(getattr(prev, name))
    for old, new in pairs:
        if old not in src:
            raise RuntimeError('change36: patch target not found in %s: %r' % (name, old[:70]))
        src = src.replace(old, new, 1)
    exec(compile(src, prev.__file__, 'exec'), prev.__dict__)


# ---------------------------------------------------------------- 8 VAT: outside EU
OUTSIDE_EU = 'Outside EU (Section 3a(2) UStG)'
prev.OUTSIDE_EU = OUTSIDE_EU
prev.TEXTS['en']['outside'] = 'Not subject to German VAT pursuant to Section 3a(2) UStG (client established outside the EU).'
prev.TEXTS['fr']['outside'] = "Non soumis à la TVA allemande conformément à l'article 3a, paragraphe 2, de l'UStG (client établi en dehors de l'UE)."
prev.TEXTS['de']['outside'] = 'Nicht der deutschen Umsatzsteuer gemäß § 3a Abs. 2 UStG unterliegend (Auftraggeber mit Sitz außerhalb der EU).'


def _is_outside(t):
    return bool(re.search(r'outside eu|3a', str(t or '').lower()))


_canonical, _exempt = prev.canonical_vat_treatment, prev.is_exempt
prev.canonical_vat_treatment = lambda t: OUTSIDE_EU if _is_outside(t) else _canonical(t)
prev.is_exempt = lambda t: _is_outside(t) or _exempt(t)
prev.VAT_CHOICES = prev.VAT_CHOICES + (OUTSIDE_EU,)
_opt = '<option>Other exemption</option>'
if _opt in str(core.MASTER_CONSOLIDATED):
    core.MASTER_CONSOLIDATED = core.MASTER_CONSOLIDATED.replace(_opt, _opt + '<option>%s</option>' % OUTSIDE_EU, 1)

# ---------------------------------------------------------------- 9 success fee row
prev.TEXTS['en']['success'] = 'Success fee'
prev.TEXTS['fr']['success'] = 'Honoraires de succès'
prev.TEXTS['de']['success'] = 'Erfolgshonorar'
_category = prev.line_category
prev.line_category = lambda lt, d='': 'success' if re.search(r'success|erfolg|succ[eè]s|réussite', str(lt or '').lower()) else _category(lt, d)

patch('build_invoice_document',
      ("for cat in ('time', 'monitoring', 'flat', 'costs'):", "for cat in ('time', 'monitoring', 'flat', 'success', 'costs'):"),
      ("label = data.get('vat_wording') or (", "label = (T['outside'] if treatment == OUTSIDE_EU else data.get('vat_wording')) or ("))

# ---------------------------------------------------------------- 10/15/18 rates, 11 VAT precedence
def _is_admin(u):
    flag = getattr(u, 'is_admin', None)
    if flag is None:
        flag = str(getattr(u, 'role', '') or '').lower().startswith('admin')
    return bool(flag)


def applicable_rate_v36(user, client, matter):
    """User+client special rate > matter/client rate > own rate. The matter/client
    rate never raises a non-admin timekeeper above his own rate (associate stays 180)."""
    try:
        special = core.UserClientRateV11.query.filter_by(user_id=user.id, client_id=client.id).first() if (user and client) else None
        if special is not None and float(special.hourly_rate or 0) > 0:
            return float(special.hourly_rate)
    except Exception:
        pass
    own = float(user.default_hourly_rate or 0) if user else 0.0
    shared = next((float(r) for r in (getattr(matter, 'matter_hourly_rate', None), getattr(client, 'client_hourly_rate', None))
                   if r is not None and float(r) > 0), 0.0)
    if shared and own and not _is_admin(user):
        return min(shared, own)
    return shared or own


prev.applicable_rate = applicable_rate_v36

patch('client_entries',
      ("if state in ('open', 'stale') and rate <= 0:", "if state in ('open', 'stale', 'draft'):"),
      ("note = (note + '; ' if note != 'unbilled' else '') + 'rate 0 on entry - hierarchy rate %.2f will be applied' % rate", "pass"))
patch('apply_draft_defaults',
      ("if float(t.applied_rate or 0) <= 0:", "if True:"),
      ("draft.vat_treatment = canonical_vat_treatment(treatment)",
       "draft.vat_treatment = canonical_vat_treatment(treatment)\n"
       "    if draft.vat_treatment == 'Standard VAT':\n"
       "        draft.vat_treatment = canonical_vat_treatment(client.vat_treatment or cf.get('vat_treatment') or '')"))


def _vat_guard(fn):
    """Every recalculation (also while editing) keeps 0 % for reverse charge / exemptions."""
    def wrapped(draft, *a, **k):
        if draft.vat_treatment:
            draft.vat_treatment = prev.canonical_vat_treatment(draft.vat_treatment)
            draft.vat_rate = 19 if (draft.vat_treatment == 'Standard VAT' and not float(draft.vat_rate or 0)) else (draft.vat_rate if draft.vat_treatment == 'Standard VAT' else 0)
            if draft.vat_treatment != 'Standard VAT':
                for l in core.FeeNoteLine.query.filter_by(draft_id=draft.id).all():
                    l.vat_rate = 0
        return fn(draft, *a, **k)
    wrapped.__name__ = getattr(fn, '__name__', 'recalc')
    return wrapped


for _n in ('recalculate_v5', 'recalculate'):
    if hasattr(core, _n):
        setattr(core, _n, _vat_guard(getattr(core, _n)))

# ---------------------------------------------------------------- 12/14 added line: timekeeper, rate, amount, VAT
_line_add = app.view_functions.get('invoice_line_add_v18')
if _line_add:
    def invoice_line_add_v36(draft_id):
        before = db.session.query(db.func.max(core.FeeNoteLine.id)).filter(core.FeeNoteLine.draft_id == draft_id).scalar() or 0
        response = _line_add(draft_id)
        draft = db.session.get(core.FeeNoteDraft, draft_id)
        uid = next((int(v) for k, v in request.form.items() if re.search('employee|user|timekeeper', k) and str(v).isdigit()), None)
        user = db.session.get(core.User, uid) if uid else None
        for line in core.FeeNoteLine.query.filter(core.FeeNoteLine.draft_id == draft_id, core.FeeNoteLine.id > before).all():
            if user and not line.timekeeper:
                line.timekeeper = user.display_name
            if draft and float(line.rate or 0) <= 0:
                line.rate = prev.applicable_rate(user, db.session.get(core.Client, draft.client_id), db.session.get(core.Matter, draft.matter_id) if draft.matter_id else None)
            if not line.amount_override and not float(line.amount or 0):
                line.amount = round(float(line.quantity or 0) * float(line.rate or 0), 2)
            if draft:
                line.vat_rate = draft.vat_rate
        if draft:
            prev.recalc(draft)
        db.session.commit()
        return response
    app.view_functions['invoice_line_add_v18'] = invoice_line_add_v36

# ---------------------------------------------------------------- 3 contacts by surname
_contacts = getattr(core, 'contacts_for_context', None)
if _contacts:
    def _surname(c):
        n = (getattr(c, 'last_name', None) or '').strip() or ((c.display_name or '').split() or [''])[-1]
        return n.casefold(), (c.display_name or '').casefold()
    core.contacts_for_context = lambda *a, **k: sorted(_contacts(*a, **k), key=_surname)

# ---------------------------------------------------------------- 13 language, 16 unbilled filter (new-invoice page)
_page = prev.NEW_INVOICE_PAGE
for old, new in (
    ("client.addEventListener('change',()=>{matter.value='';load();});",
     "client.addEventListener('change',()=>{matter.value='';const k=P.clients[client.value]||{};if(k.language)lang.value=k.language;load();});"),
    ('e=>`<tr style=', 'e=>`<tr data-state="${e.state}" style='),
    ('<h2 style="margin-top:14px">Time entries of this client</h2>',
     '<h2 style="margin-top:14px">Time entries of this client</h2>'
     '<label style="max-width:340px">Show<select id="statefilter"><option value="">All entries</option>'
     '<option value="unbilled">Unbilled only - ticks every entry not yet charged</option></select></label>'),
    ('if(client.value)load();',
     'const sf=document.getElementById("statefilter");'
     'function applyFilter(){const u=sf.value==="unbilled";tbl.querySelectorAll("tr[data-state]").forEach(tr=>{'
     'const ok=!u||tr.dataset.state==="open"||tr.dataset.state==="stale";tr.style.display=ok?"":"none";'
     'const cb=tr.querySelector("input[name=timer_ids]");if(cb&&u)cb.checked=ok;});totals();}'
     'sf.addEventListener("change",applyFilter);'
     'new MutationObserver(()=>{if(sf.value)applyFilter();}).observe(tbl,{childList:true});'
     'tbl.addEventListener("change",ev=>{if(ev.target.id==="all")tbl.querySelectorAll("tr[data-state]").forEach(tr=>{'
     'if(tr.style.display==="none"){const cb=tr.querySelector("input[name=timer_ids]");if(cb)cb.checked=false;}});totals();});'
     'if(client.value){const k=P.clients[client.value]||{};if(k.language)lang.value=k.language;load();}'),
):
    if old not in _page:
        raise RuntimeError('change36: new-invoice page target not found: %r' % old[:60])
    _page = _page.replace(old, new, 1)
prev.NEW_INVOICE_PAGE = _page

# ---------------------------------------------------------------- 1 client list, 6 draft list
CLIENTS_PAGE = '''{% extends "base.html" %}{% block content %}<h1>Client list</h1><section class="card"><div class="table-scroll"><table>
<tr><th>Client no.</th><th>Name</th><th>Language</th><th>VAT treatment</th><th>Payment terms</th><th>Hourly rate</th></tr>
{% for r in rows %}<tr><td>{{r.no}}</td><td>{{r.name}}</td><td>{{r.language}}</td><td>{{r.vat}}</td><td>{{r.terms}}</td><td>{{r.rate}}</td></tr>{% endfor %}
</table></div></section>{% endblock %}'''

DRAFTS_PAGE = '''{% extends "base.html" %}{% block content %}<h1>Open fee note drafts</h1><section class="card"><div class="table-scroll"><table>
<tr><th>Draft</th><th>Client</th><th>Matter</th><th>Date</th><th></th></tr>
{% for d in rows %}<tr><td>#{{d.id}}</td><td>{{d.client_name}}</td><td>{{d.matter_text}}</td><td>{{d.document_date}}</td>
<td><a class="button" href="{{url_for('edit_fee_note', draft_id=d.id)}}">Open</a></td></tr>
{% else %}<tr><td colspan="5">No open drafts.</td></tr>{% endfor %}</table></div></section>{% endblock %}'''


@app.get('/clients-v36')
@login_required
@admin_required
def clients_v36():
    rows = [{'no': getattr(c, 'client_number', None) or c.id, 'name': c.name, 'language': prev.language_name(c.language),
             'vat': prev.canonical_vat_treatment(c.vat_treatment) if c.vat_treatment else '-', 'terms': c.payment_terms or '',
             'rate': ('%.2f' % float(c.client_hourly_rate)) if c.client_hourly_rate is not None else ''}
            for c in core.Client.query.order_by(core.Client.id).all()]
    return render_template_string(CLIENTS_PAGE, rows=rows)


@app.get('/drafts-v36')
@login_required
@admin_required
def drafts_v36():
    rows = core.FeeNoteDraft.query.filter_by(status='Draft').order_by(core.FeeNoteDraft.id.desc()).all()
    return render_template_string(DRAFTS_PAGE, rows=rows)


# ---------------------------------------------------------------- 2 friendly "Forbidden"
@app.errorhandler(403)
def forbidden_v36(_):
    return ('<h2>Forbidden</h2><p>This page is only available to the administrator account. '
            'Please log out and sign in again with the administrator account.</p>', 403)


# ---------------------------------------------------------------- 6/7 editor script, top menu, matter form
EDITOR_JS = '''<script>(function(){const m=document.getElementById("marsip-v35-buttons"),main=document.querySelector("main")||document.body;
main.querySelectorAll("form,a").forEach(el=>{if(m&&m.contains(el))return;const u=el.getAttribute("action")||el.getAttribute("href")||"";if(/issue|download|docx|preview/i.test(u))el.style.display="none";});
if(m){const a=m.querySelector("a.button");if(a)a.textContent="1. Preview Word (check only: no number, nothing changes)";
const b=m.querySelector("form:last-of-type button");if(b)b.textContent=/Regenerate/.test(b.textContent)?"Download the issued invoice again":"2. Issue: assign number and download Word invoice";
const n=m.querySelector("p.muted");if(n)n.style.display="none";}
const dirty=new Set();main.querySelectorAll("form").forEach(f=>{if(m&&m.contains(f))return;f.addEventListener("input",()=>dirty.add(f));f.addEventListener("submit",()=>dirty.delete(f));});
window.addEventListener("beforeunload",e=>{if(dirty.size){e.preventDefault();e.returnValue="";}});})();</script>'''

# Top menu: only where an "Admin" link exists (= administrator account); copies the look of the "Invoices" link.
NAV_JS = '''<script>(function(){const as=[...document.querySelectorAll("a")],find=t=>as.find(a=>a.textContent.trim().toLowerCase()===t);
const inv=find("invoices"),adm=find("admin");if(!inv||!adm||document.getElementById("marsip-v36-navClients"))return;
const unit=inv.parentElement.tagName==="LI"?inv.parentElement:inv;let ref=unit;
[["Clients","/clients-v36"],["Drafts","/drafts-v36"]].forEach(([t,h])=>{const c=unit.cloneNode(true),a=c.tagName==="A"?c:c.querySelector("a");
a.textContent=t;a.href=h;a.removeAttribute("aria-current");a.classList.remove("active");a.id="marsip-v36-nav"+t;ref.after(c);ref=c;});})();</script>'''

# Matter record (Admin > master data): engagement date from the client, contacts by surname.
MASTER_JS = r'''<script>(function(){const E=%s;
const h=[...document.querySelectorAll("h1,h2,h3")].find(x=>/matter record/i.test(x.textContent));if(!h)return;
const root=h.closest("form")||h.parentElement,lab=t=>[...root.querySelectorAll("label")].find(l=>l.textContent.trim().toLowerCase().startsWith(t)),
sel=l=>l&&l.querySelector("select"),cl=root.querySelector("[name=client_id]")||sel(lab("client")),ct=sel(lab("linked contact")),
el=lab("engagement letter date"),eng=el&&el.querySelector("input"),ex=root.querySelector("select");
function fill(){if(!eng||!cl)return;const d=E[cl.value]||"";if(d&&(!eng.value||eng.dataset.auto==="1")){eng.value=d;eng.dataset.auto="1";}}
function key(o){const n=o.text.split("|")[0].trim().split(/\s+/);return n[n.length-1].toLowerCase()+" "+o.text.toLowerCase();}
function sortContacts(){if(!ct)return;const o=[...ct.options],keep=ct.value,rest=o.filter(x=>x.value).sort((a,b)=>key(a).localeCompare(key(b)));
ct.innerHTML="";o.filter(x=>!x.value).concat(rest).forEach(x=>ct.add(x));ct.value=keep;}
if(eng)eng.addEventListener("input",()=>{eng.dataset.auto="";});
if(cl)cl.addEventListener("change",()=>{fill();setTimeout(sortContacts,150);});
if(ex)ex.addEventListener("change",()=>setTimeout(()=>{fill();sortContacts();},150));
fill();sortContacts();})();</script>'''


@app.after_request
def pages_v36(response):
    if response.status_code != 200 or 'text/html' not in response.headers.get('Content-Type', ''):
        return response
    html = response.get_data(as_text=True)
    if '</body>' not in html:
        return response
    extra = NAV_JS
    if request.endpoint == 'master_v4':
        import json
        extra += MASTER_JS % json.dumps({str(c.id): prev.facts('client', c.id).get('engagement_letter_date', '') for c in core.Client.query.all()})
    if request.endpoint in ('edit_fee_note', 'edit_fee_note_original_v4', 'invoice_control_edit_v18') and request.view_args and request.view_args.get('draft_id'):
        draft = db.session.get(core.FeeNoteDraft, request.view_args['draft_id'])
        html = html.replace('<option>Other exemption</option>', '<option>Other exemption</option><option%s>%s</option>'
                            % (' selected' if draft and draft.vat_treatment == OUTSIDE_EU else '', OUTSIDE_EU), 1)
        extra += EDITOR_JS
    response.set_data(html.replace('</body>', extra + '</body>', 1))
    response.headers['Content-Length'] = len(response.get_data())
    return response


@app.get('/health-v36')
def health_v36():
    return {'layer': VERSION}
