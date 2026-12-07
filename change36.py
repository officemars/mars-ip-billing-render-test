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
