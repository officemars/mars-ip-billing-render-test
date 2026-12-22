"""MARS-IP change37 - fixes on top of change36.   Gunicorn entrypoint: change37:app

From the e-mail "Mars-IP Agreement" (22 Dec 2026):

1  "The button 'create an invoice' has disappeared"
   The invoice page shows the full editor inside a frame ("Full editable fee note").
   The Preview/Issue block ("Word document", id marsip-v35-buttons) must be visible INSIDE
   the editor, where the work is done. A small script runs after every other script on the
   page: inside the frame it shows the block again; on the outer page (which contains the
   frame) it hides the duplicate. Pages without a frame keep their block.

2  "VAT rate % 19" shown with "Reverse charge"
   When an invoice editor opens, an unissued exempt invoice (reverse charge / exemption /
   outside EU) is stored with VAT rate 0, so the box shows 0.

This layer does not depend on the internals of change36 (it works on top of any change36
version that imports change35), so it cannot fail at start-up because of a change36 difference.
"""
from flask import request

import change36 as prev
import change35 as v35

core, app, db = v35.core, prev.app, v35.db
VERSION = 'v37'
EDITOR_ENDPOINTS = ('edit_fee_note', 'edit_fee_note_original_v4', 'invoice_control_edit_v18')


def _f(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- 1 Preview/Issue buttons inside the editor
BUTTONS_JS = '''<script id="marsip-v37-buttons">window.addEventListener("load",function(){setTimeout(function(){
var m=document.getElementById("marsip-v35-buttons");if(!m)return;
if(window.self!==window.top){m.style.display="";}
else if(document.querySelector("iframe")){m.style.display="none";return;}
if(m.dataset.v37)return;m.dataset.v37="1";
var a=m.querySelector("a.button");if(a)a.textContent="1. Preview Word (check only: no number, nothing changes)";
var forms=m.querySelectorAll("form"),issue=null;for(var i=0;i<forms.length;i++){if(/\\/issue/.test(forms[i].getAttribute("action")||""))issue=forms[i];}
var b=issue&&issue.querySelector("button");
if(b){var again=/Regenerate|again/i.test(b.textContent);
 if(!again){b.textContent="2. Issue final invoice (assigns the number and downloads Word)";
  issue.addEventListener("submit",function(e){if(!confirm("Issue this invoice now? It receives the next invoice number and its time entries are marked as invoiced."))e.preventDefault();});}}
},0);});</script>'''


@app.after_request
def buttons_v37(response):
    if response.status_code != 200 or 'text/html' not in response.headers.get('Content-Type', '') or response.direct_passthrough:
        return response
    if request.endpoint not in EDITOR_ENDPOINTS:
        return response
    html = response.get_data(as_text=True)
    if '</body>' not in html or 'marsip-v37-buttons' in html:
        return response
    response.set_data(html.replace('</body>', BUTTONS_JS + '</body>', 1))
    response.headers['Content-Length'] = len(response.get_data())
    return response


# ---------------------------------------------------------------- 2 exempt invoices show VAT rate 0
@app.before_request
def exempt_vat_rate_v37():
    if request.method != 'GET' or request.endpoint not in EDITOR_ENDPOINTS or not request.view_args:
        return None
    draft_id = request.view_args.get('draft_id')
    if not draft_id:
        return None
    try:
        draft = db.session.get(core.FeeNoteDraft, draft_id)
        if draft and draft.status == 'Draft' and draft.vat_treatment and v35.is_exempt(draft.vat_treatment):
            if _f(draft.vat_rate) or _f(draft.vat_amount):
                draft.vat_rate = 0
                draft.vat_amount = 0
                draft.gross_total = draft.net_total
            for line in core.FeeNoteLine.query.filter_by(draft_id=draft.id).all():
                if _f(line.vat_rate):
                    line.vat_rate = 0
            db.session.commit()
    except Exception:
        db.session.rollback()
        app.logger.exception('v37 VAT normalisation failed')
    return None


@app.get('/health-v37')
def health_v37():
    # 'reviewed' tells which change36 runs underneath: True = the reviewed version from 8 Dec 2026
    return {'layer': VERSION, 'base': getattr(prev, 'VERSION', '?'),
            'change36_reviewed': hasattr(prev, 'WRAPPED'), 'wrapped': getattr(prev, 'WRAPPED', None)}
