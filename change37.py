"""MARS-IP change37 - fixes on top of change36.   Gunicorn entrypoint: change37:app

From the e-mail "Mars-IP Agreement" (22 Dec 2026):

1  "The button 'create an invoice' has disappeared"
   The invoice page shows the full editor inside a frame ("Full editable fee note").
   change36 hid the Preview/Issue block INSIDE the frame and kept the copy on the outer
   page, which sits below the ~1250 px tall frame, so it looked as if the buttons were gone.
   Now the block stays inside the editor (where the work is done) and the outer copy is
   hidden instead. Pages without a frame keep their block as before.

2  "VAT rate % 19" shown with "Reverse charge"
   Only the stored value was old (VAT amount and the Word file were already 0).
   When an invoice editor opens, an exempt invoice (reverse charge / exemption / outside EU)
   is stored with VAT rate 0, so the box shows 0.
"""
from flask import request

import change36 as prev

core, app, db = prev.core, prev.app, prev.db
VERSION = 'v37'

# ---------------------------------------------------------------- 1 keep the buttons inside the editor
_OLD = 'if(m){if(inFrame){m.style.display="none";}else{'
_NEW = ('const framed=!inFrame&&!!document.querySelector("iframe");'
        'if(m){if(framed){m.style.display="none";}else{')
if _OLD not in prev.EDITOR_JS:
    raise RuntimeError('change37: editor script target not found in change36.EDITOR_JS')
prev.EDITOR_JS = prev.EDITOR_JS.replace(_OLD, _NEW, 1)   # change36.pages_v36 reads this global per request


# ---------------------------------------------------------------- 2 exempt invoices show VAT rate 0
@app.before_request
def exempt_vat_rate_v37():
    if request.method != 'GET' or request.endpoint not in prev.EDITOR_ENDPOINTS or not request.view_args:
        return None
    draft_id = request.view_args.get('draft_id')
    if not draft_id:
        return None
    try:
        draft = db.session.get(core.FeeNoteDraft, draft_id)
        if draft and draft.status == 'Draft' and draft.vat_treatment and prev.prev.is_exempt(draft.vat_treatment):
            if prev._f(draft.vat_rate) or prev._f(draft.vat_amount):
                draft.vat_rate = 0
                draft.vat_amount = 0
                draft.gross_total = draft.net_total
            for line in core.FeeNoteLine.query.filter_by(draft_id=draft.id).all():
                if prev._f(line.vat_rate):
                    line.vat_rate = 0
            db.session.commit()
    except Exception:
        db.session.rollback()
        app.logger.exception('v37 VAT normalisation failed')
    return None


@app.get('/health-v37')
def health_v37():
    return {'layer': VERSION, 'base': prev.VERSION, 'wrapped': prev.WRAPPED}
