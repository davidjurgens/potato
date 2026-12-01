"""
Solo Mode Routes

Flask routes for Solo Mode human-LLM collaborative annotation.
Provides endpoints for:
- Setup and configuration
- Prompt review and editing
- Edge case labeling
- Main annotation workflow
- Disagreement resolution
- Validation and status
"""

import json
import logging
import traceback
from flask import (
    Blueprint,
    render_template,
    request,
    jsonify,
    redirect,
    url_for,
    session,
    Response,
)
from functools import wraps
from typing import Any, Dict, Optional

from .manager import get_solo_mode_manager
from .phase_controller import SoloPhase
from potato.item_state_management import get_item_state_manager

logger = logging.getLogger(__name__)

# Create blueprint
solo_mode_bp = Blueprint('solo_mode', __name__, url_prefix='/solo')


@solo_mode_bp.context_processor
def _codebook_tray_flag():
    """Render the codebook tray on solo pages only when a codebook is
    configured. codebook.js no longer probes /api/codebook to decide; the
    tray's presence in the page is the gate, as on the annotation page."""
    try:
        from potato.codebook.api import codebook_enabled
        from potato.flask_server import config as _config
        return {'codebook_ui_enabled': bool(codebook_enabled(_config))}
    except Exception:
        return {'codebook_ui_enabled': False}


@solo_mode_bp.context_processor
def _visited_phases():
    """Phases the workflow actually entered, so the stepper can tell a step
    that was done from one that was skipped (both are 'behind' the current
    phase). Names use the template's underscore form."""
    try:
        manager = get_solo_mode_manager()
        if manager is None:
            return {}
        visited = {'setup', manager.get_current_phase().to_str().replace('-', '_')}
        for t in manager.phase_controller.get_transition_history():
            visited.add(t.to_phase.to_str().replace('-', '_'))
            visited.add(t.from_phase.to_str().replace('-', '_'))
        return {'visited_solo_phases': visited}
    except Exception:
        return {}


def solo_mode_required(f):
    """Decorator to ensure Solo Mode is enabled and initialized."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        manager = get_solo_mode_manager()
        if manager is None:
            return jsonify({'error': 'Solo Mode not enabled'}), 400
        return f(*args, **kwargs)
    return decorated_function


def login_required(f):
    """Decorator to require user authentication."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'username' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function


def api_login_required(f):
    """Like login_required but returns JSON 401 instead of redirecting.

    Intended for /api/* endpoints called by JS, where a 302 to /login is
    useless (fetch follows it and gets HTML, not JSON).
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'username' not in session:
            return jsonify({'error': 'Authentication required'}), 401
        return f(*args, **kwargs)
    return decorated_function


from potato.server_utils.origin_check import same_origin_required


# Admin gate for destructive ops (forced phase transitions, refinement approval,
# etc.). Routed through the shared RBAC layer so the shared admin API key remains
# a superuser bypass (unchanged behavior) while role-based admins also pass.
from potato.server_utils.rbac import require_permission, Permission

admin_required = require_permission(Permission.VIEW_ADMIN_DASHBOARD)


def _stamp_codebook_provenance(instance_id: str, username: str) -> None:
    """Re-stamp this instance with the current codebook revision now that
    a human has (re-)decided its label — annotate(), disagreement
    resolution, periodic review, and final validation all finalize a
    human label and should call this.

    Without it, the codebook tray's "Review" worklist (instances flagged
    stale because the codebook changed since they were labeled) never
    clears: that worklist is driven entirely by comparing each instance's
    stamped revision against the current one, and revisiting/resolving
    the instance here doesn't move that stamp unless this runs. No-op
    unless the project uses a codebook; never allowed to break the save.
    """
    try:
        from potato.codebook.api import codebook_enabled
        from potato.flask_server import config as _config
        if codebook_enabled(_config):
            from potato.codebook import record_annotation
            record_annotation(
                _config.get('task_dir', '.'),
                _config.get('annotation_task_name') or 'default',
                instance_id, username,
            )
    except Exception:
        logger.debug(
            "Codebook provenance stamp skipped for %s", instance_id,
            exc_info=True,
        )


def _link_codebook_code(instance_id: str, label: Any, username: str) -> None:
    """Link this instance to the codebook code matching its label
    (Solo Mode's scheme labels *are* code names when the scheme has
    codebook: true), replacing any link left over from an earlier label.

    This is what lets a codebook edit's review-flag be scoped to just the
    instances that actually used the affected code (via
    codebook.service._restamp / store.affected_annotation_ids) instead of
    either the whole project or nothing — without it, nothing ever
    populates the annotation<->code link table Solo Mode's labeling never
    touched, and scoping isn't possible at all. No-op unless the project
    uses a codebook, or the label doesn't match a code (free-text
    schemas); never allowed to break the save.
    """
    try:
        from potato.codebook.api import codebook_enabled
        from potato.flask_server import config as _config
        if not codebook_enabled(_config):
            return
        if label is None:
            return

        from potato.codebook.codebook import Codebook
        from potato.codebook import service as codebook_service

        task_dir = _config.get('task_dir', '.')
        project = _config.get('annotation_task_name') or 'default'

        cb = Codebook.load(task_dir, project)
        target = next(
            (d for d in cb.details_in_order() if d.get('name') == str(label)),
            None,
        )
        if target is None:
            return  # label doesn't correspond to a codebook code

        # Drop any link from a *different* code (an earlier label, before
        # a relabel) so an instance always points at exactly the code
        # matching its current label, never a stale extra one.
        for existing in codebook_service.codes_on(task_dir, instance_id):
            if existing.get('code_id') != target['id']:
                codebook_service.remove_code(
                    task_dir, annotation_id=instance_id,
                    code_id=existing['code_id'])

        codebook_service.apply_code(
            task_dir, project=project, annotation_id=instance_id,
            code_id=target['id'], created_by=username,
        )
    except Exception:
        logger.debug(
            "Codebook code-link skipped for %s", instance_id, exc_info=True,
        )


def _current_user_stale_items(username: str) -> list:
    """This user's codebook-review worklist: instances they labeled under
    an older codebook revision, each with the codes added since. []
    (never raises) if the project doesn't use a codebook."""
    try:
        from potato.codebook.api import codebook_enabled
        from potato.flask_server import config as _config
        if not codebook_enabled(_config):
            return []
        from potato.codebook import stale_instances
        return stale_instances(
            _config.get('task_dir', '.'),
            _config.get('annotation_task_name') or 'default',
            username,
        )
    except Exception:
        logger.debug("Codebook staleness check skipped", exc_info=True)
        return []


def _current_user_stale_ids(username: str) -> set:
    return {str(it['instance_id']) for it in _current_user_stale_items(username)}


# =============================================================================
# User Routes
# =============================================================================

@solo_mode_bp.route('/setup', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def setup():
    """
    Solo Mode setup page.

    GET: Display setup form for task description
    POST: Process task description and advance to prompt review
    """
    manager = get_solo_mode_manager()
    current_phase = manager.get_current_phase()

    # Guard: setup is only valid while still in SETUP phase. Once the user has
    # advanced (and possibly started annotating), re-submission would silently
    # overwrite task_description and append a stale prompt version.
    already_configured = current_phase != SoloPhase.SETUP

    if request.method == 'POST':
        if already_configured:
            return render_template(
                'solo/setup.html',
                error=(
                    f'Setup is already complete (current phase: '
                    f'{current_phase.name.lower().replace("_", " ")}). '
                    'Return to status to continue, or visit the prompt editor '
                    'to refine your annotation prompt.'
                ),
                phase=current_phase.name.lower(),
                already_configured=True,
            ), 409

        task_description = request.form.get('task_description', '')

        if task_description:
            manager.set_task_description(task_description)
            # An explicit configured prompt (solo_mode.initial_prompt) wins, so a
            # project can ship the exact base prompt the LLM should see (the
            # codebook block is appended to it at label time). Otherwise
            # "Generate prompt": the revision model writes the first prompt from
            # the description and the schemes. Without one (or if it gives
            # nothing back) the description is wrapped as before, and the
            # version says so.
            configured_prompt = manager.app_config.get('solo_mode', {}).get('initial_prompt')
            drafted = None
            if not configured_prompt:
                try:
                    drafted = manager.prompt_manager.draft_prompt(task_description)
                except Exception:
                    logger.exception("Solo setup: prompt synthesis failed")
            if configured_prompt:
                manager.create_prompt_version(
                    configured_prompt,
                    created_by='user_setup',
                    source_description='Initial prompt from solo_mode.initial_prompt')
            elif drafted is not None:
                prompt_text, explanation = drafted
                manager.create_prompt_version(
                    prompt_text, created_by='llm_synthesis',
                    source_description=("Written by the revision model from the task "
                                        f"description. {explanation}").strip())
            else:
                manager.create_prompt_version(
                    f"Label the following text according to this task: {task_description}",
                    created_by='user_setup',
                    source_description=(
                        'Initial prompt from task description, not rewritten: '
                        + (getattr(manager.prompt_manager, 'last_draft_failure', None)
                           or 'no revision model answered')))
            manager.advance_to_phase(SoloPhase.PROMPT_REVIEW)
            return redirect(url_for('solo_mode.prompt_editor'))

        return render_template(
            'solo/setup.html',
            error='Please provide a task description',
            phase=current_phase.name.lower(),
            already_configured=False,
            default_task_description=manager.app_config.get('task_description', ''),
        )

    return render_template(
        'solo/setup.html',
        phase=current_phase.name.lower(),
        already_configured=already_configured,
        default_task_description=manager.app_config.get('task_description', ''),
    )


@solo_mode_bp.route('/prompt', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def prompt_editor():
    """
    Prompt review and editing page.

    GET: Display current prompt with editing interface
    POST: Update prompt and optionally advance to edge case synthesis
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        action = request.form.get('action', '')

        if action == 'update':
            new_prompt = request.form.get('prompt', '')
            if new_prompt:
                manager.update_prompt(new_prompt, source='manual_edit')
                return jsonify({'success': True})
            return jsonify({'error': 'Prompt cannot be empty'}), 400

        elif action == 'advance':
            # Move to edge case synthesis. Only a legal move from
            # PROMPT_REVIEW — if this fires from PROMPT_VALIDATION (post
            # edge cases) the transition is illegal and silently no-ops,
            # which is exactly the "generate edge cases" button doing
            # nothing from the verify screen that prompted this comment.
            # The verify screen no longer offers this action (see 'revise'
            # below); kept as-is for the initial prompt-review screen.
            try:
                manager.advance_to_phase(SoloPhase.EDGE_CASE_SYNTHESIS)
            except ValueError:
                pass  # Already past this phase
            return redirect(url_for('solo_mode.edge_cases'))

        elif action == 'revise':
            # From the verify screen: the prompt needs more work, go back
            # and edit it (optionally regenerating edge cases from there).
            try:
                manager.advance_to_phase(SoloPhase.PROMPT_REVIEW)
            except ValueError:
                pass  # Already in or past this phase
            return redirect(url_for('solo_mode.prompt_editor'))

        elif action == 'skip_to_annotation':
            # Skip edge cases (from the initial review), or continue on to
            # annotation (from the verify screen after edge cases) —
            # either way the destination is the same.
            try:
                manager.advance_to_phase(SoloPhase.PARALLEL_ANNOTATION)
            except ValueError:
                pass  # Already in or past this phase
            return redirect(url_for('solo_mode.annotate'))

    # Get prompt history
    prompt_history = []
    for pv in manager.get_all_prompt_versions():
        prompt_history.append({
            'version': pv.version,
            'prompt': pv.prompt_text,
            'source': pv.created_by,
            # Why this version reads as it does: the editor showed only the
            # source, so a fallback prompt never said why it was one.
            'note': pv.source_description,
            'timestamp': pv.created_at.isoformat(),
        })

    current_phase = manager.get_current_phase()

    # Verifying the prompt post-edge-cases: the thing that actually
    # changed is the codebook block injected at labeling time, not the
    # base prompt text above (codebook edits never touch current_prompt).
    # Give the template a real instance to preview the assembled prompt
    # against, same mechanism as the annotate screen's "Prompt the LLM
    # sees" panel.
    preview_instance_id = None
    if current_phase == SoloPhase.PROMPT_VALIDATION:
        try:
            ism = get_item_state_manager()
            if ism.instance_id_ordering:
                preview_instance_id = ism.instance_id_ordering[0]
        except Exception:
            pass

    return render_template(
        'solo/prompt_editor.html',
        current_prompt=manager.get_current_prompt_text(),
        prompt_history=prompt_history,
        phase=current_phase.name.lower(),
        preview_instance_id=preview_instance_id,
        gold_configured=bool(manager.config.gold.file),
    )


@solo_mode_bp.route('/edge-cases', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def edge_cases():
    """
    Edge case labeling page.

    GET: Display edge cases for labeling
    POST: Submit label for an edge case
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        case_id = request.form.get('case_id')
        label = request.form.get('label')
        notes = request.form.get('notes', '')

        if case_id and label:
            manager.record_edge_case_label(case_id, label, notes)

            # Check if all edge cases are labeled
            unlabeled = manager.edge_case_synthesizer.get_unlabeled_edge_cases()
            if not unlabeled:
                # Advance to contrast-set review — the labels just recorded
                # are exactly what generate_contrast_pairs() needs. A
                # duplicate/near-simultaneous submit (e.g. a double-click)
                # can race here: both requests see an empty `unlabeled`
                # list before either has advanced the phase, so the second
                # call targets a phase we're already in/past — not a real
                # error, just a lost race.
                try:
                    manager.advance_to_phase(SoloPhase.CONTRAST_SET_REVIEW)
                except ValueError:
                    pass
                return redirect(url_for('solo_mode.contrast_sets'))

            # The edge-cases form is a native (non-AJAX) POST, so redirect back
            # to the page to render the next unlabeled case. Returning JSON here
            # left the user staring at raw {"success": ...} text with no way
            # forward through the UI.
            return redirect(url_for('solo_mode.edge_cases'))

        return redirect(url_for('solo_mode.edge_cases'))

    # Generate edge cases if needed
    if manager.get_current_phase() == SoloPhase.EDGE_CASE_SYNTHESIS:
        unlabeled = manager.edge_case_synthesizer.get_unlabeled_edge_cases()

        if not unlabeled:
            # Synthesize new edge cases, grounded in a sample of the
            # project's real instances so cases read as plausible
            # perturbations of actual data rather than invented scenarios.
            ism = get_item_state_manager()
            sample_ids = ism.instance_id_ordering[:5]
            existing_examples = [
                manager._get_instance_text(iid) for iid in sample_ids
            ]
            manager.edge_case_synthesizer.synthesize_edge_cases(
                task_description=manager.get_task_description() or '',
                prompt=manager.get_current_prompt_text(),
                num_cases=5,
                existing_examples=existing_examples,
            )
            unlabeled = manager.edge_case_synthesizer.get_unlabeled_edge_cases()

        # Advance to labeling phase. Edge case synthesis is a slow LLM
        # call (10-30s) — a second request that arrives while the first
        # is still synthesizing (double-click, refresh, a second tab)
        # will also see phase == EDGE_CASE_SYNTHESIS and reach this same
        # line; whichever one loses the race is trying to transition into
        # a phase we're already in, which is a lost race, not a real
        # error (this is the same defensive pattern annotate() already
        # uses for its own auto-advance calls below).
        try:
            manager.advance_to_phase(SoloPhase.EDGE_CASE_LABELING)
        except ValueError:
            pass

    # Get edge cases to display
    unlabeled = manager.edge_case_synthesizer.get_unlabeled_edge_cases()
    current_case = unlabeled[0] if unlabeled else None

    # Get available labels from config
    labels = manager.get_available_labels()

    return render_template(
        'solo/edge_cases.html',
        current_case=current_case.to_dict() if current_case else None,
        remaining_count=len(unlabeled),
        labels=labels,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/contrast-sets', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def contrast_sets():
    """
    Contrast-set writing page: for each labeled edge case with a genuine
    second boundary label, the human writes their own minimal edit that
    should flip it from one to the other.

    GET: Display the next unwritten contrast pair, or a summary once all
         pairs are written and rules have been proposed.
    POST: Submit the human's edit for a pair, or continue past the summary.
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        if request.form.get('action') == 'continue':
            session.pop('contrast_proposals_created', None)
            try:
                manager.advance_to_phase(SoloPhase.PROMPT_VALIDATION)
            except ValueError:
                pass  # Already past this phase — lost a double-submit race
            return redirect(url_for('solo_mode.prompt_editor'))

        pair_id = request.form.get('pair_id')
        edited_text = request.form.get('edited_text')
        notes = request.form.get('notes', '')

        action = request.form.get('action')
        if action in ('skip_one', 'skip_all'):
            # Writing contrast pairs is optional: skip this one, or the rest.
            # Pairs already written still turn into rule proposals.
            manager.skip_contrast_pairs(pair_id if action == 'skip_one' else None)
            if not manager.contrast_set_generator.get_unreviewed_pairs():
                result = manager.propose_rules_from_contrast_pairs()
                session['contrast_proposals_created'] = result.get(
                    'proposals_created', 0)
            return redirect(url_for('solo_mode.contrast_sets'))

        if pair_id and edited_text:
            recorded = manager.record_contrast_edit(
                pair_id, edited_text, notes=notes)
            if not recorded:
                # Empty or unchanged from the original — nothing to learn
                # from it, so don't advance; the form re-renders with the
                # same pair still pending.
                return redirect(url_for('solo_mode.contrast_sets'))

            unreviewed = manager.contrast_set_generator.get_unreviewed_pairs()
            if not unreviewed:
                # All pairs written — propose rules now so the summary
                # screen can report what was staged, then wait for the
                # user to continue rather than auto-advancing the phase.
                result = manager.propose_rules_from_contrast_pairs()
                session['contrast_proposals_created'] = result.get(
                    'proposals_created', 0)

            return redirect(url_for('solo_mode.contrast_sets'))

        return redirect(url_for('solo_mode.contrast_sets'))

    # Prepare contrast pairs if needed
    if manager.get_current_phase() == SoloPhase.CONTRAST_SET_REVIEW:
        if not manager.contrast_set_generator.pairs:
            manager.generate_contrast_pairs()

    unreviewed = manager.contrast_set_generator.get_unreviewed_pairs()
    current_pair = unreviewed[0] if unreviewed else None
    current_pair_dict = current_pair.to_dict() if current_pair else None

    proposals_created = session.get('contrast_proposals_created')
    has_pairs = bool(manager.contrast_set_generator.pairs)

    return render_template(
        'solo/contrast_sets.html',
        current_pair=current_pair_dict,
        remaining_count=len(unreviewed),
        all_reviewed=(current_pair is None),
        has_pairs=has_pairs,
        proposals_created=proposals_created,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/codebook-review')
@login_required
@solo_mode_required
def codebook_review():
    """Mandatory stop for instances labeled under an older codebook
    revision. annotate() redirects here whenever this user has any
    outstanding, and each "Go" link routes back into annotate() for that
    specific instance — which the gate there lets through because it's
    one of the flagged ids, not a request for new work."""
    manager = get_solo_mode_manager()
    user_id = session.get('username', 'anonymous')

    items = _current_user_stale_items(user_id)
    if not items:
        # Cleared since the redirect that sent them here (e.g. two tabs,
        # or they just finished the last one) — nothing left to gate on.
        return redirect(url_for('solo_mode.annotate'))

    return render_template(
        'solo/codebook_review.html',
        items=items,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/annotate', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def annotate():
    """
    Main annotation page for Solo Mode.

    GET: Display next instance for annotation
    POST: Submit annotation for an instance
    """
    manager = get_solo_mode_manager()
    user_id = session.get('username', 'anonymous')

    # Setup guard: annotating needs a prompt, which Setup creates. Without
    # one (Setup not completed, or jumped straight to /solo/annotate) the LLM
    # can't label and the screen is a dead end — send the user to Setup.
    if not manager.get_current_prompt_text():
        return redirect(url_for('solo_mode.setup'))

    # Codebook-review gate: instances this user labeled under an older
    # codebook revision must be re-confirmed before new work is handed
    # out. Previously this was purely advisory (a badge in the tray you
    # could ignore forever); now it's mandatory. Only blocks requests for
    # a *new* instance — a request for one of the flagged instances
    # itself (the "Go" link from the review page/tray) passes through so
    # the review can actually happen.
    if request.method == 'GET':
        requested_id = request.args.get('instance_id')
        stale_ids = _current_user_stale_ids(user_id)
        # True once the user has actually clicked "Go" on a specific
        # flagged item — used below so *that* request isn't itself
        # bounced to a different mandatory queue (disagreements) before
        # it ever reaches the instance the user is trying to resolve.
        reviewing_stale_item = (
            requested_id is not None and requested_id in stale_ids
        )
        if stale_ids and not reviewing_stale_item:
            return redirect(url_for('solo_mode.codebook_review'))

        # Disagreement gate: the live annotate-and-submit path already
        # redirects to /disagreements the moment a disagreement happens
        # in front of the user, but the background labeling thread can
        # also find one on its own — retroactively comparing an LLM
        # prediction against an instance the human labeled earlier, out
        # of order, with no request in flight to redirect anywhere at
        # that moment (see manager.check_and_advance_to_autonomous).
        # Catch that case here so it can't just sit unresolved while the
        # workflow moves on toward Complete. Skipped while
        # reviewing_stale_item: without this, a pending disagreement
        # anywhere in the project silently hijacks every "Go" click from
        # the codebook-review queue and reroutes it to /disagreements
        # instead — the review item never becomes reachable at all, and
        # from the user's side that reads as "Go does nothing".
        if not reviewing_stale_item:
            # Re-evaluate the end-of-annotation gate live (it otherwise
            # only updates via the dashboard's readiness poll) so landing
            # on /annotate directly reflects it too. Takes priority over
            # the plain disagreements gate below: once nothing's left for
            # a human and agreement is still short, there's nothing more
            # for the human to do here except choose how to proceed — see
            # manager._check_final_gate().
            manager._check_final_gate()
            if manager.needs_final_override_choice:
                return redirect(url_for('solo_mode.final_override'))
            if manager.get_pending_disagreements():
                return redirect(url_for('solo_mode.disagreements'))

    # Reaching the annotate screen means parallel annotation has begun.
    # Two ways in leave the phase behind PARALLEL_ANNOTATION: coming
    # straight from edge-case validation (PROMPT_VALIDATION), or using
    # edge_cases.html's "Start Annotation" skip link when there were no
    # edge cases to label (leaves the phase at EDGE_CASE_LABELING, since
    # that phase can't jump directly to PARALLEL_ANNOTATION — it now
    # passes through CONTRAST_SET_REVIEW too). Either way, walk forward
    # through the legitimate transition chain so the phase stepper
    # reflects where the user actually is instead of getting stuck
    # showing "Edge Cases"/"Prompt" while the annotate screen is what's
    # on screen.
    if manager.get_current_phase() == SoloPhase.EDGE_CASE_LABELING:
        try:
            manager.advance_to_phase(SoloPhase.CONTRAST_SET_REVIEW)
        except ValueError:
            pass
    if manager.get_current_phase() == SoloPhase.CONTRAST_SET_REVIEW:
        try:
            manager.advance_to_phase(SoloPhase.PROMPT_VALIDATION)
        except ValueError:
            pass
    if manager.get_current_phase() == SoloPhase.PROMPT_VALIDATION:
        try:
            manager.advance_to_phase(SoloPhase.PARALLEL_ANNOTATION)
        except ValueError:
            pass

    if request.method == 'POST':
        instance_id = request.form.get('instance_id')
        annotation = request.form.get('annotation')

        if instance_id and annotation:
            # The page says whether it showed the LLM's suggestion before this
            # answer, and whether the answer came from the Accept button. An
            # older page that sends neither leaves the blind/shown split alone.
            visible = request.form.get('suggestion_visible')
            # Make sure the LLM has labeled this instance before recording
            # the human's answer, so it is compared now and any disagreement
            # is surfaced immediately (the page's own prefetch is often still
            # queued behind background labeling when a fast human submits).
            # Best-effort: on failure the human label is kept and compared
            # once a prediction lands (manager.set_llm_prediction).
            try:
                manager.get_or_create_llm_suggestion(instance_id)
            except Exception as e:
                logger.warning(f"LLM label before compare failed for {instance_id}: {e}")
            manager.record_human_annotation(
                instance_id, annotation, user_id,
                suggestion_visible=(None if visible is None else visible == '1'),
                accepted_suggestion=request.form.get('accepted_suggestion') == '1',
            )
            _stamp_codebook_provenance(instance_id, user_id)
            _link_codebook_code(instance_id, annotation, user_id)

            # Check for disagreements
            if manager.check_for_disagreement(instance_id, annotation):
                # Redirect to disagreement resolution
                session['disagreement_instance'] = instance_id
                return redirect(url_for('solo_mode.disagreements'))

            # The agreement gate. It used to run only once the human had no
            # items left, so a study that reached the threshold kept serving
            # the human items the LLM was meant to take over.
            if manager.check_and_advance_to_autonomous():
                return redirect(url_for('solo_mode.status'))

            # Periodic review of low-confidence LLM labels (due every
            # periodic_review_interval fresh LLM labels).
            if manager.check_and_enter_periodic_review():
                return redirect(url_for('solo_mode.review'))

            # Review of newly-clustered edge-case rule categories.
            if manager.check_and_enter_rule_review():
                return redirect(url_for('solo_mode.rule_review'))

            # Get next instance
            return redirect(url_for('solo_mode.annotate'))

        return jsonify({'error': 'Missing instance_id or annotation'}), 400

    # The threshold can also be crossed by LLM labels compared against
    # earlier human labels in the background, between two page loads.
    if (manager.check_and_advance_to_autonomous()
            or manager.get_current_phase() == SoloPhase.AUTONOMOUS_LABELING):
        # Once the LLM has taken over, the annotate page stops serving items.
        return redirect(url_for('solo_mode.status'))

    # Get next instance ID — or a specific one requested via ?instance_id=,
    # which is how the codebook tray's review-worklist "Go" button (and the
    # Back/Next nav below) jump to a particular instance (solo mode has no
    # AJAX instance navigation, so these are full-page links to this route).
    requested_id = request.args.get('instance_id')
    instance_id, nav = _resolve_nav_instance(manager, user_id, requested_id)

    # Get available labels (needed for all render paths)
    labels = manager.get_available_labels()

    if instance_id is None:
        # Check if annotation is complete (atomic check-and-advance).
        # check_autonomous_readiness() is the diagnostic sibling of the
        # older check_and_advance_to_autonomous() — same trigger, but
        # when it's not ready it also says *why* (agreement below
        # threshold, a disagreement still pending, not enough
        # comparisons yet), so "Caught up for now" doesn't leave the
        # user staring at a page with no idea whether anything is
        # actually still blocking Auto Label from starting.
        readiness = manager.check_autonomous_readiness()
        if readiness.get('advanced'):
            return redirect(url_for('solo_mode.status'))

        return render_template(
            'solo/annotate.html',
            instance=None,
            instance_id=None,
            labels=labels,
            message='No more instances available',
            phase=manager.get_current_phase().name.lower(),
            stats=manager.get_annotation_stats(user_id),
            nav=nav,
            relabel=manager.get_relabel_progress(),
            codebook_relabel=manager.get_codebook_relabel_progress(),
            existing_label=None,
            autonomous_blockers=readiness.get('blockers') or [],
        )

    # Get full instance data
    try:
        ism = get_item_state_manager()
        item = ism.get_item(instance_id)
        instance = {
            'id': instance_id,
            'text': item.get_displayed_text(),
            'data': item.get_data(),
        }
    except ValueError as e:
        logger.error(f"ItemStateManager not initialized when fetching instance {instance_id}: {e}")
        return render_template(
            'solo/annotate.html',
            instance=None,
            instance_id=None,
            labels=labels,
            message='Error: Item state manager not available. Please restart the server.',
            phase=manager.get_current_phase().name.lower(),
            nav=nav,
            existing_label=None,
            relabel=manager.get_relabel_progress(),
            codebook_relabel=manager.get_codebook_relabel_progress(),
        )
    except KeyError as e:
        logger.error(f"Instance {instance_id} not found in ItemStateManager: {e}")
        return render_template(
            'solo/annotate.html',
            instance=None,
            instance_id=None,
            labels=labels,
            message=f'Error: Instance {instance_id} not found.',
            phase=manager.get_current_phase().name.lower(),
            nav=nav,
            existing_label=None,
            relabel=manager.get_relabel_progress(),
            codebook_relabel=manager.get_codebook_relabel_progress(),
        )

    # Was this instance already labeled by this human? (true when Back/Next
    # nav or the codebook worklist "Go" button lands on a prior instance) —
    # lets the template show "Update label" instead of "Submit" and
    # pre-select the existing choice.
    existing_label = manager.get_human_label_for_instance(instance_id)

    return render_template(
        'solo/annotate.html',
        instance=instance,
        instance_id=instance_id,
        labels=labels,
        annotation_type=manager.get_annotation_type(),
        phase=manager.get_current_phase().name.lower(),
        stats=manager.get_annotation_stats(user_id),
        nav=nav,
        existing_label=existing_label,
        relabel=manager.get_relabel_progress(),
        codebook_relabel=manager.get_codebook_relabel_progress(),
    )


# Cap how many instance IDs we keep in the session's Back/Next history so
# the session cookie can't grow unbounded over a long annotation run.
_NAV_HISTORY_CAP = 200


def _resolve_nav_instance(manager, user_id, requested_id):
    """Resolve which instance to show and update the Back/Next history.

    The history is a simple visited-instances stack kept in the session
    (``solo_nav_history`` + ``solo_nav_pos``). Landing on an explicit
    ``?instance_id=`` (Back/Next links, or the codebook worklist's "Go"
    button) moves the cursor to that id without disturbing the rest of the
    stack; a plain "next" request (no id) either resumes moving forward
    through history the annotator already visited, or — once at the
    frontier — asks the instance selector for a brand new instance and
    appends it.

    Returns:
        (instance_id, nav) where nav is a dict of
        {can_back, can_forward, back_id, forward_id} for the template.
    """
    history = session.get('solo_nav_history', [])
    pos = session.get('solo_nav_pos', -1)

    if requested_id:
        instance_id = requested_id
        if 0 <= pos < len(history) and history[pos] == instance_id:
            pass  # already here
        elif instance_id in history:
            pos = history.index(instance_id)
        else:
            history.append(instance_id)
            pos = len(history) - 1
    elif 0 <= pos < len(history) - 1:
        # Previously went Back — a plain "next" resumes toward the
        # frontier instead of picking a brand new instance.
        pos += 1
        instance_id = history[pos]
    elif (0 <= pos < len(history)
          and history[pos] not in manager.human_labeled_ids):
        # At the frontier and the item being shown there was never answered
        # (the user opened another page and came back, or reloaded): show it
        # again instead of silently skipping to a new one.
        instance_id = history[pos]
    else:
        instance_id = manager.get_next_instance_for_human(user_id)
        if instance_id is not None:
            history.append(instance_id)
            pos = len(history) - 1

    if len(history) > _NAV_HISTORY_CAP:
        trim = len(history) - _NAV_HISTORY_CAP
        history = history[trim:]
        pos -= trim

    session['solo_nav_history'] = history
    session['solo_nav_pos'] = pos

    can_back = pos > 0
    can_forward = 0 <= pos < len(history) - 1
    nav = {
        'can_back': can_back,
        'can_forward': can_forward,
        'back_id': history[pos - 1] if can_back else None,
        'forward_id': history[pos + 1] if can_forward else None,
    }
    return instance_id, nav


@solo_mode_bp.route('/llm-suggestion', methods=['GET'])
@login_required
@solo_mode_required
def llm_suggestion():
    """JSON: the LLM's suggested label for ``instance_id``, labeling it on
    demand if the background thread hasn't reached it yet.

    Lets the annotate screen always show the model's take on the instance
    in front of the human, with a visible "thinking" state, rather than
    silently depending on background timing.
    """
    manager = get_solo_mode_manager()
    instance_id = request.args.get('instance_id')
    if not instance_id:
        return jsonify({'error': 'Missing instance_id'}), 400

    # A blind item withholds the suggestion until the human has answered
    # (solo_mode.suggestions); fetching it here would undo the blinding.
    if (not manager.suggestion_visible_before_label(instance_id)
            and instance_id not in manager.human_labeled_ids):
        return jsonify({'available': False, 'blind': True})

    suggestion = manager.get_or_create_llm_suggestion(instance_id)
    if suggestion is None:
        return jsonify({'available': False})
    return jsonify({'available': True, **suggestion})


@solo_mode_bp.route('/prompt-preview', methods=['GET'])
@login_required
@solo_mode_required
def prompt_preview():
    """JSON: the exact prompt (and its component sections) the LLM would be
    given for ``instance_id``, plus the current codebook revision.

    Backs the "Prompt the LLM sees" panel on the annotate screen. Read-only
    — it never queries the model, so it's safe to refresh after editing the
    codebook to watch the ``## Codebook`` block change.
    """
    manager = get_solo_mode_manager()
    instance_id = request.args.get('instance_id')
    if not instance_id:
        return jsonify({'error': 'Missing instance_id'}), 400

    preview = manager.get_prompt_preview(instance_id)
    if preview is None:
        return jsonify({'error': 'No preview available for this instance'}), 404
    return jsonify(preview)


@solo_mode_bp.route('/api/distill-options', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def distill_options():
    """GET the effective codebook->prompt distill options (YAML defaults
    merged with any live override); POST a partial override for the
    current session. Backs the Options control next to the "Prompt the
    LLM sees" panel."""
    from .distill_options import effective_options, save_override

    manager = get_solo_mode_manager()

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        state_dir = manager.config.state_dir
        if not state_dir:
            return jsonify({'error': 'Solo mode has no state_dir configured'}), 400
        merged = save_override(state_dir, data)
        return jsonify({'options': {**effective_options(manager.config), **merged}})

    return jsonify({'options': effective_options(manager.config)})


@solo_mode_bp.route('/api/prompt-feedback', methods=['GET'])
@login_required
@solo_mode_required
def prompt_feedback():
    """LLM-generated targeted feedback on the current prompt (advisory
    only — never edits anything). Backs the "Get Feedback" button next
    to the "Prompt the LLM sees" panel."""
    manager = get_solo_mode_manager()
    instance_id = request.args.get('instance_id')
    result = manager.get_prompt_feedback(instance_id)
    code = 200
    if result.get('reason') and not result.get('feedback'):
        code = 503
    return jsonify(result), code


@solo_mode_bp.route('/disagreements', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def disagreements():
    """
    Disagreement resolution page.

    GET: Display disagreement for resolution
    POST: Submit resolution decision
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        if request.form.get('action') == 'refine_with_edge_cases':
            # Detour: disagreement rate is high enough that resolving one
            # instance at a time isn't fixing the underlying ambiguity —
            # offer to synthesize/label fresh edge cases to sharpen the
            # guidelines instead. Existing edge cases (if any) are shown
            # first; edge_cases() only synthesizes new ones while in
            # EDGE_CASE_SYNTHESIS with none unlabeled.
            try:
                manager.advance_to_phase(
                    SoloPhase.EDGE_CASE_SYNTHESIS,
                    reason='High disagreement rate during annotation',
                )
            except ValueError:
                pass
            return redirect(url_for('solo_mode.edge_cases'))

        disagreement_id = request.form.get('disagreement_id')
        resolution = request.form.get('resolution')  # 'human', 'llm', or custom label
        notes = request.form.get('notes', '')

        if disagreement_id and resolution:
            # disagreement_id is "instance_id:schema_name"
            parts = disagreement_id.split(':', 1)
            instance_id = parts[0]
            schema_name = parts[1] if len(parts) > 1 else 'default'

            # Resolve "human"/"llm" to the actual label value
            actual_label = resolution
            if resolution == 'human':
                # Use the human's label
                disagreement = manager.get_disagreement(instance_id)
                if disagreement:
                    actual_label = disagreement.get('human_label', resolution)
            elif resolution == 'llm':
                # Use the LLM's label
                pred = manager.get_llm_prediction_for_instance(instance_id)
                if pred:
                    actual_label = pred.get('label', resolution)

            manager.resolve_disagreement(
                instance_id, schema_name, actual_label, resolved_by='human',
                notes=notes
            )
            _stamp_codebook_provenance(
                instance_id, session.get('username', 'anonymous'))
            _link_codebook_code(
                instance_id, actual_label, session.get('username', 'anonymous'))

            # Check for more disagreements
            pending = manager.get_pending_disagreements()
            if not pending:
                # Return to annotation
                return redirect(url_for('solo_mode.annotate'))

            return redirect(url_for('solo_mode.disagreements'))

        # The form posts normally (no AJAX). A missing/empty resolution — e.g.
        # the user accepted an LLM label that came back blank — shouldn't dump a
        # raw JSON 400 to the page; send them back to re-pick a resolution.
        return redirect(url_for('solo_mode.disagreements'))

    # Get current disagreement
    instance_id = session.pop('disagreement_instance', None)
    if instance_id:
        disagreement = manager.get_disagreement(instance_id)
    else:
        # Get next pending disagreement
        pending = manager.get_pending_disagreements()
        disagreement = manager.get_disagreement(pending[0]) if pending else None

    if disagreement is None:
        return redirect(url_for('solo_mode.annotate'))

    # Get available labels
    labels = manager.get_available_labels()

    # Suggest an edge-case-labeling detour once there's enough signal that
    # the disagreement isn't a one-off: agreement rate has dipped below
    # threshold across enough compared instances.
    metrics = manager.get_agreement_metrics()
    thresholds = manager.config.thresholds
    suggest_edge_cases = (
        metrics.total_compared >= thresholds.edge_case_suggestion_min_compared
        and metrics.agreement_rate < thresholds.edge_case_suggestion_agreement_rate
    )

    return render_template(
        'solo/disagreement.html',
        disagreement=disagreement,
        labels=labels,
        phase=manager.get_current_phase().name.lower(),
        suggest_edge_cases=suggest_edge_cases,
        agreement_rate=metrics.agreement_rate,
    )


@solo_mode_bp.route('/final-override', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def final_override():
    """
    Reached when there's nothing left for a human to label and agreement
    is still below threshold (manager._check_final_gate() sets
    needs_final_override_choice). Offers two ways forward: proceed to
    autonomous labeling anyway with the current codebook, or roll back
    to whichever past codebook version had the best recorded agreement
    and re-verify it with a fresh relabel sweep before proceeding.

    GET: Show current agreement plus the version history to pick from.
    POST: Apply the chosen action.
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        action = request.form.get('action')
        username = session.get('username', 'anonymous')

        if action == 'proceed_anyway':
            manager.clear_final_gate_flags()
            manager.phase_controller.transition_to(
                SoloPhase.AUTONOMOUS_LABELING,
                reason=f'Manual override by {username} below agreement threshold',
            )
            return redirect(url_for('solo_mode.status'))

        if action == 'use_version':
            try:
                revision = int(request.form.get('revision', ''))
            except (TypeError, ValueError):
                revision = None
            if revision is not None:
                manager.restore_codebook_version(revision, actor=username)
            return redirect(url_for('solo_mode.final_override'))

        return redirect(url_for('solo_mode.final_override'))

    metrics = manager.get_agreement_metrics()
    threshold = manager.config.thresholds.end_human_annotation_agreement
    history = sorted(
        (
            {'revision': rev, **entry}
            for rev, entry in manager.codebook_version_history.items()
            if entry.get('agreement_rate') is not None
        ),
        key=lambda e: e['agreement_rate'], reverse=True,
    )
    relabel_progress = manager.get_codebook_relabel_progress()

    return render_template(
        'solo/final_override.html',
        agreement_rate=metrics.agreement_rate,
        threshold=threshold,
        sample_size=metrics.total_compared,
        history=history,
        relabel_progress=relabel_progress,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/review', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def review():
    """
    Periodic review of low-confidence LLM labels.

    GET: Display instances for review
    POST: Submit review decision
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        instance_id = request.form.get('instance_id')
        decision = request.form.get('decision')  # 'approve', 'correct'
        corrected_label = request.form.get('corrected_label')

        if instance_id and decision:
            final_label = None
            if decision == 'approve':
                manager.approve_llm_label(instance_id)
                pred = manager.get_llm_prediction_for_instance(instance_id)
                final_label = pred.get('label') if pred else None
            elif decision == 'correct' and corrected_label:
                manager.correct_llm_label(instance_id, corrected_label)
                final_label = corrected_label
            username = session.get('username', 'anonymous')
            _stamp_codebook_provenance(instance_id, username)
            _link_codebook_code(instance_id, final_label, username)

            return redirect(url_for('solo_mode.review'))

        return jsonify({'error': 'Invalid review data'}), 400

    # Get instances for review
    instances = manager.get_instances_for_review()

    if not instances:
        # Reset review counter and return to annotation.
        manager.validation_tracker.reset_periodic_review_counter()
        if manager.get_current_phase() == SoloPhase.PERIODIC_REVIEW:
            try:
                manager.advance_to_phase(
                    SoloPhase.ACTIVE_ANNOTATION,
                    reason="Periodic review complete",
                )
            except ValueError:
                pass
        return redirect(url_for('solo_mode.annotate'))

    # Get available labels
    labels = manager.get_available_labels()

    return render_template(
        'solo/review.html',
        instances=instances,
        current_instance=instances[0] if instances else None,
        labels=labels,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/validation', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def validation():
    """
    Final validation of LLM-only labeled instances.

    GET: Display validation interface
    POST: Submit validation result
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        instance_id = request.form.get('instance_id')
        human_label = request.form.get('human_label')
        notes = request.form.get('notes', '')

        if instance_id and human_label:
            manager.record_validation(instance_id, human_label, notes)
            _stamp_codebook_provenance(
                instance_id, session.get('username', 'anonymous'))
            _link_codebook_code(
                instance_id, human_label, session.get('username', 'anonymous'))

            # Stash the comparison so the next GET can reveal it — the
            # human just gave an independent judgment without seeing the
            # LLM's label (see get_validation_samples()), so the reveal
            # only happens now, after that judgment is locked in.
            session['last_validation_comparison'] = (
                manager.get_validation_comparison(instance_id))

            # Check if validation is complete
            progress = manager.get_validation_progress()
            if progress['remaining'] == 0:
                manager.advance_to_phase(SoloPhase.COMPLETED)
                return redirect(url_for('solo_mode.status'))

            return redirect(url_for('solo_mode.validation'))

        return jsonify({'error': 'Missing validation data'}), 400

    # Get validation samples — deliberately no llm_label/llm_confidence
    # here; get_validation_samples() only returns instance_id/text so the
    # human's judgment is independent, not anchored on the LLM's answer.
    samples = manager.get_validation_samples()

    # Reveal the previous instance's comparison once, then clear it —
    # it should only appear immediately after the submission that produced it.
    last_comparison = session.pop('last_validation_comparison', None)

    # Get progress
    progress = manager.get_validation_progress()

    # Nothing left to validate (e.g. the human already labeled every instance,
    # so there are no LLM-only samples): complete the workflow instead of
    # dead-ending on an empty "Validation Complete" page with no way forward.
    if (not samples and progress.get('remaining', 0) == 0
            and manager.get_current_phase() == SoloPhase.FINAL_VALIDATION):
        manager.advance_to_phase(SoloPhase.COMPLETED)
        return redirect(url_for('solo_mode.status'))

    current_sample = samples[0] if samples else None

    # Get available labels
    labels = manager.get_available_labels()

    return render_template(
        'solo/validation.html',
        current_sample=current_sample,
        last_comparison=last_comparison,
        progress=progress,
        labels=labels,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/rules', methods=['GET', 'POST'])
@login_required
@solo_mode_required
def rule_review():
    """
    Edge case rule review page.

    GET: Display aggregated categories for review
    POST: Submit approval/rejection for a category
    """
    manager = get_solo_mode_manager()

    if request.method == 'POST':
        category_id = request.form.get('category_id')
        action = request.form.get('action')  # 'approve' or 'reject'
        notes = request.form.get('notes', '')

        if category_id and action:
            ecr = manager.edge_case_rule_manager
            if action == 'approve':
                ecr.approve_category(category_id, notes)
            elif action == 'reject':
                ecr.reject_category(category_id, notes)

            # Check if more categories pending
            pending = ecr.get_pending_categories()
            if not pending:
                # All reviewed - return to annotation
                current_phase = manager.get_current_phase()
                if current_phase == SoloPhase.RULE_REVIEW:
                    manager.advance_to_phase(
                        SoloPhase.ACTIVE_ANNOTATION,
                        reason="All rule categories reviewed"
                    )
                return redirect(url_for('solo_mode.annotate'))

            return redirect(url_for('solo_mode.rule_review'))

        return jsonify({'error': 'Missing category_id or action'}), 400

    # Get rule data
    ecr = manager.edge_case_rule_manager
    pending = ecr.get_pending_categories()
    approved = ecr.get_approved_categories()
    rejected = ecr.get_rejected_categories()
    stats = ecr.get_stats()

    # Nothing left to review — don't strand the user on an empty page in the
    # RULE_REVIEW phase; hand back to active annotation.
    if not pending and manager.get_current_phase() == SoloPhase.RULE_REVIEW:
        try:
            manager.advance_to_phase(
                SoloPhase.ACTIVE_ANNOTATION,
                reason="No rule categories pending",
            )
        except ValueError:
            pass
        return redirect(url_for('solo_mode.annotate'))

    # Build category details with member rules
    categories_with_rules = []
    for cat in pending:
        member_rules = []
        for rid in cat.member_rule_ids:
            rule = ecr.get_rule(rid)
            if rule:
                member_rules.append(rule.to_dict())
        categories_with_rules.append({
            'category': cat.to_dict(),
            'member_rules': member_rules,
        })

    return render_template(
        'solo/rule_review.html',
        pending_categories=categories_with_rules,
        approved_count=len(approved),
        rejected_count=len(rejected),
        stats=stats,
        phase=manager.get_current_phase().name.lower(),
    )


@solo_mode_bp.route('/')
@login_required
@solo_mode_required
def entry():
    """Where to land in Solo Mode: the screen for the current phase. Home
    sends a solo-mode project's annotators here instead of the regular
    annotation page, so a new user starts at Setup and a returning one
    resumes where they left off."""
    manager = get_solo_mode_manager()

    # Debug configs (local testing / demos) always land on Setup after
    # login, so a walkthrough starts from the first screen. From there the
    # Debug Tools reset on the dashboard, or the links Setup shows once the
    # task is configured, lead on.
    from potato.flask_server import config as _config
    if _config.get('debug', False):
        return redirect(url_for('solo_mode.setup'))

    phase = manager.get_current_phase()
    by_phase = {
        SoloPhase.SETUP: 'solo_mode.setup',
        SoloPhase.PROMPT_REVIEW: 'solo_mode.prompt_editor',
        SoloPhase.EDGE_CASE_SYNTHESIS: 'solo_mode.edge_cases',
        SoloPhase.EDGE_CASE_LABELING: 'solo_mode.edge_cases',
        SoloPhase.CONTRAST_SET_REVIEW: 'solo_mode.contrast_sets',
        SoloPhase.PROMPT_VALIDATION: 'solo_mode.prompt_editor',
        SoloPhase.PARALLEL_ANNOTATION: 'solo_mode.annotate',
        SoloPhase.ACTIVE_ANNOTATION: 'solo_mode.annotate',
        SoloPhase.DISAGREEMENT_RESOLUTION: 'solo_mode.disagreements',
    }
    return redirect(url_for(by_phase.get(phase, 'solo_mode.status')))


@solo_mode_bp.route('/status')
@login_required
@solo_mode_required
def status():
    """
    Solo Mode status dashboard.

    Tabbed dashboard with:
    - Overview: annotation progress, agreement, LLM stats
    - Edge Case Rules: inline rule review with approve/reject
    - Rule Clusters: D3.js scatter plot visualization
    """
    manager = get_solo_mode_manager()

    # Lazy import to avoid circular dependencies at module load (same
    # pattern as admin_required below).
    from potato.flask_server import config as _config
    debug_mode = _config.get('debug', False)

    # Edge case rule data
    edge_case_rule_stats = None
    pending_categories = []
    approved_count = 0
    rejected_count = 0

    if manager._edge_case_rule_manager is not None:
        ecr = manager.edge_case_rule_manager
        edge_case_rule_stats = ecr.get_stats()
        approved_count = len(ecr.get_approved_categories())
        rejected_count = len(ecr.get_rejected_categories())

        for cat in ecr.get_pending_categories():
            member_rules = []
            for rid in cat.member_rule_ids:
                rule = ecr.get_rule(rid)
                if rule:
                    member_rules.append(rule.to_dict())
            pending_categories.append({
                'category': cat.to_dict(),
                'member_rules': member_rules,
            })

    return render_template(
        'solo/status.html',
        phase=manager.get_current_phase().name.lower(),
        phase_name=manager.get_current_phase().name,
        annotation_stats=manager.get_annotation_stats(),
        agreement_metrics=manager.get_agreement_metrics(),
        llm_stats=manager.get_llm_labeling_stats(),
        validation_progress=manager.get_validation_progress(),
        anchoring=manager.get_anchoring_stats(),
        edge_case_rule_stats=edge_case_rule_stats,
        pending_categories=pending_categories,
        approved_count=approved_count,
        rejected_count=rejected_count,
        debug_mode=debug_mode,
    )


# =============================================================================
# Admin API Routes
# =============================================================================

@solo_mode_bp.route('/api/status')
@api_login_required
@solo_mode_required
def api_status():
    """Get comprehensive Solo Mode status."""
    manager = get_solo_mode_manager()

    return jsonify({
        'phase': manager.get_current_phase().name.lower(),
        'phase_name': manager.get_current_phase().name,
        'annotation_stats': manager.get_annotation_stats(),
        'agreement_metrics': manager.get_agreement_metrics().to_dict(),
        'llm_stats': manager.get_llm_labeling_stats(),
        'validation_progress': manager.get_validation_progress(),
        'should_end_human_annotation': manager.should_end_human_annotation(),
        'codebook_relabel_progress': manager.get_codebook_relabel_progress(),
        'curriculum': manager.get_curriculum_status(),
        'anchoring': manager.get_anchoring_stats(),
        'spend_refusal': manager.get_spend_refusal(),
    })


@solo_mode_bp.route('/api/autonomous-labeling/check', methods=['POST'])
@login_required
@solo_mode_required
def api_check_autonomous_labeling():
    """Manually check autonomous-labeling progress and finish the phase
    if it's actually done. Safe to call repeatedly/on a timer — backs the
    dashboard's live indicator while this phase runs, and restarts the
    background thread if it should be running but isn't (e.g. after a
    server restart)."""
    manager = get_solo_mode_manager()
    return jsonify(manager.check_autonomous_labeling_progress())


@solo_mode_bp.route('/api/autonomous-readiness/check', methods=['POST'])
@login_required
@solo_mode_required
def api_check_autonomous_readiness():
    """Check whether Parallel/Active Annotation is ready to hand off to
    Autonomous Labeling, and advance if so — reporting *why* not if it
    isn't (agreement below threshold, not enough comparisons yet, a
    disagreement still pending). Safe to call repeatedly/on a timer.

    check_and_advance_to_autonomous() (what actually gates the
    transition) only ever runs inside annotate()'s GET handler, so once
    there's nothing left to annotate, nothing re-checks it if you're just
    sitting on the dashboard — this is what the dashboard polls instead.
    """
    manager = get_solo_mode_manager()
    return jsonify(manager.check_autonomous_readiness())


@solo_mode_bp.route('/api/relabel-status')
@solo_mode_required
def api_relabel_status():
    """Progress of the current relabel wave — instances that need a fresh
    label because the prompt changed since they were last labeled. Backs
    the spinner/progress bar next to the Agreement stat."""
    manager = get_solo_mode_manager()
    return jsonify(manager.get_relabel_progress())


@solo_mode_bp.route('/api/current-agreement')
@solo_mode_required
def api_current_agreement():
    """Agreement rate scoped to the prompt version currently in effect
    (as opposed to ``agreement_metrics``, which is cumulative across every
    prompt version ever used). Backs the "Refresh Agreement" control."""
    manager = get_solo_mode_manager()
    return jsonify(manager.get_current_version_agreement())


@solo_mode_bp.route('/api/prompts')
@api_login_required
@solo_mode_required
def api_prompts():
    """Get prompt version history."""
    manager = get_solo_mode_manager()

    history = []
    for pv in manager.get_all_prompt_versions():
        history.append({
            'version': pv.version,
            'prompt': pv.prompt_text,
            'source': pv.created_by,
            'timestamp': pv.created_at.isoformat(),
            'changes': pv.source_description,
        })

    return jsonify({
        'current_prompt': manager.get_current_prompt_text(),
        'current_version': manager.current_prompt_version,
        'history': history,
    })


@solo_mode_bp.route('/api/predictions')
@api_login_required
@solo_mode_required
def api_predictions():
    """Get all LLM predictions."""
    manager = get_solo_mode_manager()

    predictions = manager.get_all_llm_predictions()
    # Serialize predictions to dicts
    serialized = {
        iid: {s: p.to_dict() for s, p in schemas.items()}
        for iid, schemas in predictions.items()
    }

    return jsonify({
        'count': len(predictions),
        'predictions': serialized,
    })


@solo_mode_bp.route('/api/advance-phase', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_advance_phase():
    """Manually advance to a specific phase.

    force=True bypasses the phase transition graph and can corrupt workflow
    state; it requires admin authentication via X-API-Key.
    """
    manager = get_solo_mode_manager()

    payload = request.get_json(silent=True) or {}
    target_phase = payload.get('phase')
    if not target_phase:
        return jsonify({'error': 'Missing target phase'}), 400

    force = bool(payload.get('force', False))
    if force:
        # Route through RBAC so the shared key/debug superuser AND role-based
        # admins are honored; preserves the force-specific 403 message.
        from potato.server_utils.rbac import get_rbac_manager, Permission
        if not get_rbac_manager().check(
            Permission.VIEW_ADMIN_DASHBOARD, request, session
        ):
            return jsonify({
                'error': 'force=True requires admin authentication',
            }), 403

    try:
        phase = SoloPhase.from_str(target_phase)
    except (ValueError, KeyError):
        return jsonify({'error': f'Unknown phase: {target_phase}'}), 400

    try:
        success = manager.advance_to_phase(phase, force=force)

        if success:
            return jsonify({
                'success': True,
                'new_phase': manager.get_current_phase().name.lower(),
            })
        else:
            return jsonify({
                'error': (
                    f'Invalid phase transition from '
                    f'{manager.get_current_phase().name} to {phase.name}'
                ),
                'current_phase': manager.get_current_phase().name.lower(),
            }), 400

    except ValueError as e:
        return jsonify({
            'error': str(e),
            'current_phase': manager.get_current_phase().name.lower(),
        }), 400


@solo_mode_bp.route('/api/pause-labeling', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_pause_labeling():
    """Pause background LLM labeling."""
    manager = get_solo_mode_manager()

    if not manager.is_background_labeling_running():
        return jsonify({'error': 'LLM labeling thread not running'}), 400

    manager.pause_background_labeling()
    return jsonify({'success': True, 'paused': True})


@solo_mode_bp.route('/api/resume-labeling', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_resume_labeling():
    """Resume background LLM labeling."""
    manager = get_solo_mode_manager()

    if not manager.is_background_labeling_running():
        return jsonify({'error': 'LLM labeling thread not running'}), 400

    manager.resume_background_labeling()
    return jsonify({'success': True, 'paused': False})

@solo_mode_bp.route('/api/start-labeling', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_start_labeling():
    """Start background LLM labeling."""
    manager = get_solo_mode_manager()
    success = manager.start_background_labeling()
    if success:
        return jsonify({'success': True, 'message': 'LLM labeling started'})
    refusal = manager.get_spend_refusal()
    if refusal:
        # 402: refused for money, so the page's response.ok check sees it.
        return jsonify({'success': False, 'message': refusal}), 402
    return jsonify({'success': False, 'message': 'Already running or failed to start'})


@solo_mode_bp.route('/api/spend')
@api_login_required
@solo_mode_required
def api_spend():
    """AI spend for this project: total, cap, estimate for what is left."""
    return jsonify(get_solo_mode_manager().get_spend_summary())

@solo_mode_bp.route('/api/optimize-prompt', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_optimize_prompt():
    """Trigger prompt optimization."""
    manager = get_solo_mode_manager()

    # Access the (lazily-constructed) optimizer explicitly. Don't guard with
    # hasattr(): hasattr() swallows any exception raised while building the
    # property and would mislabel a real init failure as "not configured".
    try:
        optimizer = manager.prompt_optimizer if manager is not None else None
    except Exception:
        logger.error("Prompt optimizer failed to initialize: %s", traceback.format_exc())
        return jsonify({'error': 'Prompt optimizer failed to initialize'}), 500

    if optimizer is None:
        return jsonify({'error': 'Prompt optimizer not configured'}), 400

    try:
        result = optimizer.optimize()
        return jsonify({
            'success': True,
            'result': result,
        })
    except Exception as e:
        logger.error("Prompt optimization failed: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/disagreements')
@api_login_required
@solo_mode_required
def api_disagreements():
    """Get all disagreements and their status.

    Reads from the manager's authoritative `disagreement_ids` set (populated
    inside record_human_label). Keeps /api/disagreements consistent with the
    Overview card and with get_agreement_metrics().
    """
    manager = get_solo_mode_manager()

    pending = manager.get_pending_disagreements()
    total = len(manager.disagreement_ids)
    resolved = max(total - len(pending), 0)

    return jsonify({
        'total': total,
        'pending': len(pending),
        'resolved': resolved,
        'pending_ids': pending,
    })


@solo_mode_bp.route('/api/edge-cases')
@api_login_required
@solo_mode_required
def api_edge_cases():
    """Get edge case status."""
    manager = get_solo_mode_manager()

    if manager.edge_case_synthesizer:
        return jsonify(manager.edge_case_synthesizer.get_status())

    return jsonify({
        'total_edge_cases': 0,
        'labeled': 0,
        'unlabeled': 0,
    })


@solo_mode_bp.route('/api/rules')
@api_login_required
@solo_mode_required
def api_rules():
    """Get all edge case rules and their status."""
    manager = get_solo_mode_manager()
    ecr = manager.edge_case_rule_manager

    rules = [r.to_dict() for r in ecr.get_all_rules()]
    return jsonify({
        'rules': rules,
        'stats': ecr.get_stats(),
    })


@solo_mode_bp.route('/api/rules/categories')
@api_login_required
@solo_mode_required
def api_rules_categories():
    """Get aggregated edge case rule categories."""
    manager = get_solo_mode_manager()
    ecr = manager.edge_case_rule_manager

    categories = []
    for cat in ecr.get_all_categories():
        member_rules = []
        for rid in cat.member_rule_ids:
            rule = ecr.get_rule(rid)
            if rule:
                member_rules.append(rule.to_dict())
        categories.append({
            'category': cat.to_dict(),
            'member_rules': member_rules,
        })

    return jsonify({'categories': categories})


@solo_mode_bp.route('/api/rules/approve', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_rules_approve():
    """Approve or reject an edge case rule category."""
    manager = get_solo_mode_manager()
    ecr = manager.edge_case_rule_manager

    data = request.json or {}
    category_id = data.get('category_id')
    action = data.get('action', 'approve')
    notes = data.get('notes', '')

    if not category_id:
        return jsonify({'error': 'Missing category_id'}), 400

    if action == 'approve':
        success = ecr.approve_category(category_id, notes)
    elif action == 'reject':
        success = ecr.reject_category(category_id, notes)
    else:
        return jsonify({'error': f'Invalid action: {action}'}), 400

    return jsonify({'success': success})


@solo_mode_bp.route('/api/rules/apply', methods=['POST'])
@admin_required
@solo_mode_required
def api_rules_apply():
    """Inject approved rules into the annotation prompt."""
    manager = get_solo_mode_manager()

    try:
        result = manager.apply_approved_rules()
        return jsonify(result)
    except Exception as e:
        logger.error("Error applying approved rules: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/rules/cluster', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_rules_cluster():
    """Manually trigger rule clustering."""
    manager = get_solo_mode_manager()
    manager._trigger_rule_clustering()
    return jsonify({'success': True, 'message': 'Clustering triggered'})


@solo_mode_bp.route('/api/rules/viz-data')
@api_login_required
@solo_mode_required
def api_rules_viz_data():
    """Return 2D-projected rule embeddings for D3 scatter plot visualization."""
    manager = get_solo_mode_manager()
    ecr = manager.edge_case_rule_manager
    rules = ecr.get_all_rules()

    if not rules:
        return jsonify({'points': [], 'clusters': []})

    # Project to 2D
    try:
        from .rule_clusterer import RuleClusterer
        clusterer = RuleClusterer(manager.config, manager.solo_config)
        coords = clusterer.project_to_2d(rules)
    except Exception as e:
        logger.warning(f"Rule projection failed: {e}")
        coords = [(0.0, 0.0)] * len(rules)

    # Build points
    points = []
    for i, rule in enumerate(rules):
        x, y = coords[i] if i < len(coords) else (0.0, 0.0)
        cat = ecr.get_category_for_rule(rule.id)
        points.append({
            'x': float(x),
            'y': float(y),
            'rule_id': rule.id,
            'rule_text': rule.rule_text,
            'cluster_id': rule.cluster_id,
            'category_id': cat.id if cat else None,
            'category_summary': cat.summary_rule if cat else None,
            'confidence': rule.source_confidence,
            'instance_id': rule.instance_id,
            'approved': rule.approved,
            'reviewed': rule.reviewed,
        })

    # Build cluster info with centroids
    clusters = []
    for cat in ecr.get_all_categories():
        member_indices = [
            i for i, r in enumerate(rules) if r.cluster_id == cat.id
        ]
        if member_indices:
            cx = sum(coords[i][0] for i in member_indices) / len(member_indices)
            cy = sum(coords[i][1] for i in member_indices) / len(member_indices)
        else:
            cx, cy = 0.0, 0.0

        clusters.append({
            'id': cat.id,
            'summary_rule': cat.summary_rule,
            'centroid_x': float(cx),
            'centroid_y': float(cy),
            'size': len(cat.member_rule_ids),
            'approved': cat.approved,
            'reviewed': cat.reviewed,
        })

    return jsonify({'points': points, 'clusters': clusters})


@solo_mode_bp.route('/api/confusion-analysis')
@api_login_required
@solo_mode_required
def api_confusion_analysis():
    """Get full confusion analysis with enriched patterns and heatmap data."""
    manager = get_solo_mode_manager()

    try:
        return jsonify(manager.get_confusion_analysis_full())
    except Exception as e:
        logger.error("Confusion analysis failed: %s", traceback.format_exc())
        return jsonify({'enabled': False, 'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/confusion-analysis/root-cause', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_confusion_root_cause():
    """Generate root cause analysis for a confusion pattern."""
    manager = get_solo_mode_manager()

    data = request.json or {}
    predicted = data.get('predicted_label')
    actual = data.get('actual_label')

    if not predicted or not actual:
        return jsonify({'error': 'Missing predicted_label or actual_label'}), 400

    # Find the pattern
    analysis = manager.get_confusion_analysis_full()
    if not analysis.get('enabled'):
        return jsonify({'error': 'Confusion analysis not enabled'}), 400

    pattern_data = None
    for p in analysis.get('patterns', []):
        if p['predicted_label'] == predicted and p['actual_label'] == actual:
            pattern_data = p
            break

    if pattern_data is None:
        return jsonify({'error': f'Pattern {predicted}->{actual} not found'}), 404

    # Build a ConfusionPattern from the data
    from .confusion_analyzer import ConfusionPattern, ConfusionExample
    pattern = ConfusionPattern(
        predicted_label=predicted,
        actual_label=actual,
        count=pattern_data['count'],
        percent=pattern_data['percent'],
        examples=[
            ConfusionExample(
                instance_id=e['instance_id'],
                text=e.get('text', ''),
                llm_reasoning=e.get('llm_reasoning'),
                llm_confidence=e.get('llm_confidence'),
            )
            for e in pattern_data.get('examples', [])
        ],
    )

    analyzer = manager.confusion_analyzer
    root_cause = analyzer.generate_root_cause(pattern)

    if root_cause is None:
        return jsonify({
            'error': 'No LLM endpoint available for root cause analysis'
        }), 503

    return jsonify({'success': True, 'root_cause': root_cause})


@solo_mode_bp.route('/api/confusion-analysis/suggest-guideline', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_confusion_suggest_guideline():
    """Suggest a guideline to address a confusion pattern."""
    manager = get_solo_mode_manager()

    data = request.json or {}
    predicted = data.get('predicted_label')
    actual = data.get('actual_label')

    if not predicted or not actual:
        return jsonify({'error': 'Missing predicted_label or actual_label'}), 400

    # Find the pattern
    analysis = manager.get_confusion_analysis_full()
    if not analysis.get('enabled'):
        return jsonify({'error': 'Confusion analysis not enabled'}), 400

    pattern_data = None
    for p in analysis.get('patterns', []):
        if p['predicted_label'] == predicted and p['actual_label'] == actual:
            pattern_data = p
            break

    if pattern_data is None:
        return jsonify({'error': f'Pattern {predicted}->{actual} not found'}), 404

    from .confusion_analyzer import ConfusionPattern, ConfusionExample
    pattern = ConfusionPattern(
        predicted_label=predicted,
        actual_label=actual,
        count=pattern_data['count'],
        percent=pattern_data['percent'],
        examples=[
            ConfusionExample(
                instance_id=e['instance_id'],
                text=e.get('text', ''),
                llm_reasoning=e.get('llm_reasoning'),
                llm_confidence=e.get('llm_confidence'),
            )
            for e in pattern_data.get('examples', [])
        ],
        root_cause=pattern_data.get('root_cause'),
    )

    analyzer = manager.confusion_analyzer

    # Generate root cause first if not already available
    if not pattern.root_cause:
        pattern.root_cause = analyzer.generate_root_cause(pattern)

    current_prompt = manager.get_current_prompt_text()
    suggestion = analyzer.suggest_guideline(pattern, current_prompt)

    if suggestion is None:
        return jsonify({
            'error': 'No LLM endpoint available for guideline suggestion'
        }), 503

    return jsonify({
        'success': True,
        'suggestion': suggestion,
        'root_cause': pattern.root_cause,
    })


@solo_mode_bp.route('/api/refinement-status')
@api_login_required
@solo_mode_required
def api_refinement_status():
    """Get refinement loop status and cycle history."""
    manager = get_solo_mode_manager()
    return jsonify(manager.get_refinement_status())


@solo_mode_bp.route('/api/refinement/trigger', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_refinement_trigger():
    """Manually trigger a refinement cycle."""
    manager = get_solo_mode_manager()

    if not manager.config.refinement_loop.enabled:
        return jsonify({'error': 'Refinement loop not enabled'}), 400

    try:
        result = manager.trigger_refinement_cycle()
        return jsonify(result)
    except Exception as e:
        logger.error("Refinement trigger failed: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/reannotation-report')
@api_login_required
@solo_mode_required
def api_reannotation_report():
    """Get before/after accuracy report for re-annotated instances."""
    manager = get_solo_mode_manager()
    return jsonify(manager.get_reannotation_report())


@solo_mode_bp.route('/api/refinement/reset', methods=['POST'])
@admin_required
@solo_mode_required
def api_refinement_reset():
    """Reset the refinement loop, allowing new cycles."""
    manager = get_solo_mode_manager()

    if not manager.config.refinement_loop.enabled:
        return jsonify({'error': 'Refinement loop not enabled'}), 400

    manager.refinement_loop.reset()
    # Also reset the validated framework's failure counter
    if hasattr(manager, '_refinement_consecutive_failures'):
        manager._refinement_consecutive_failures = 0
    return jsonify({'success': True, 'message': 'Refinement loop reset'})


@solo_mode_bp.route('/api/debug/full_reset', methods=['POST'])
@admin_required
@solo_mode_required
def api_debug_full_reset():
    """Debug-only: wipe the codebook and all Solo Mode tracking state and
    restart the workflow at the SETUP phase, for easier local testing.

    Does not touch underlying annotation output storage. Admin-gated
    (X-API-Key) since this is destructive.
    """
    manager = get_solo_mode_manager()
    try:
        result = manager.full_reset()
    except Exception as e:
        logger.error("Solo Mode full_reset failed: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500
    return jsonify({
        'success': True,
        'message': 'Codebook and Solo Mode state reset',
        **result,
    })


@solo_mode_bp.route('/api/refinement/log')
@api_login_required
@solo_mode_required
def api_refinement_log():
    """Get the full log of refinement cycles (validated framework only).

    Returns each cycle's result including whether it was applied, dry-run,
    candidates, per-candidate val accuracy, and the baseline score.
    """
    manager = get_solo_mode_manager()
    log = manager.get_refinement_log() if hasattr(manager, 'get_refinement_log') else []
    return jsonify({'log': log, 'count': len(log)})


@solo_mode_bp.route('/api/refinement/pending')
@api_login_required
@solo_mode_required
def api_refinement_pending():
    """Get refinement candidates awaiting admin approval.

    Only populated when refinement_loop.require_approval is True. Each entry
    includes the proposed change, validation scores, and rationale so an
    admin can decide whether to apply.
    """
    manager = get_solo_mode_manager()
    pending = manager.get_pending_refinements() if hasattr(manager, 'get_pending_refinements') else []
    return jsonify({'pending': pending, 'count': len(pending)})


@solo_mode_bp.route('/api/refinement/approve', methods=['POST'])
@admin_required
@solo_mode_required
def api_refinement_approve():
    """Apply a pending refinement candidate. Triggers re-annotation on apply."""
    manager = get_solo_mode_manager()
    data = request.get_json(silent=True) or {}
    index = data.get('index')
    if index is None or not isinstance(index, int):
        return jsonify({'error': 'Missing integer index'}), 400

    if not hasattr(manager, 'approve_pending_refinement'):
        return jsonify({'error': 'Validated refinement not available'}), 400

    result = manager.approve_pending_refinement(index)
    status = 200 if result.get('success') else 400
    return jsonify(result), status


@solo_mode_bp.route('/api/refinement/reject', methods=['POST'])
@admin_required
@solo_mode_required
def api_refinement_reject():
    """Reject a pending refinement candidate."""
    manager = get_solo_mode_manager()
    data = request.get_json(silent=True) or {}
    index = data.get('index')
    if index is None or not isinstance(index, int):
        return jsonify({'error': 'Missing integer index'}), 400

    if not hasattr(manager, 'reject_pending_refinement'):
        return jsonify({'error': 'Validated refinement not available'}), 400

    result = manager.reject_pending_refinement(index)
    status = 200 if result.get('success') else 400
    return jsonify(result), status


@solo_mode_bp.route('/api/refinement/strategies')
@api_login_required
@solo_mode_required
def api_refinement_strategies():
    """List available refinement strategies and their metadata."""
    try:
        from .refinement import list_strategies
        return jsonify({'strategies': list_strategies()})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@solo_mode_bp.route('/api/labeling-functions')
@api_login_required
@solo_mode_required
def api_labeling_functions():
    """Get all labeling functions and their stats."""
    manager = get_solo_mode_manager()

    status = manager.get_labeling_function_status()
    if not status.get('enabled'):
        return jsonify({'enabled': False})

    functions = [
        f.to_dict()
        for f in manager.labeling_function_manager.get_all_functions()
    ]

    return jsonify({
        **status,
        'functions': functions,
    })


@solo_mode_bp.route('/api/labeling-functions/extract', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_labeling_functions_extract():
    """Trigger labeling function extraction from high-confidence predictions."""
    manager = get_solo_mode_manager()

    if not manager.config.labeling_functions.enabled:
        return jsonify({'error': 'Labeling functions not enabled'}), 400

    try:
        result = manager.extract_labeling_functions()
        return jsonify(result)
    except Exception as e:
        logger.error("Labeling function extraction failed: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/labeling-functions/<function_id>/toggle', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_labeling_function_toggle(function_id):
    """Toggle a labeling function's enabled state."""
    manager = get_solo_mode_manager()

    if not manager.config.labeling_functions.enabled:
        return jsonify({'error': 'Labeling functions not enabled'}), 400

    new_state = manager.labeling_function_manager.toggle_function(function_id)
    if new_state is None:
        return jsonify({'error': f'Function {function_id} not found'}), 404

    return jsonify({'success': True, 'function_id': function_id, 'enabled': new_state})


@solo_mode_bp.route('/api/labeling-functions/stats')
@api_login_required
@solo_mode_required
def api_labeling_functions_stats():
    """Get labeling function statistics."""
    manager = get_solo_mode_manager()
    return jsonify(manager.get_labeling_function_status())


@solo_mode_bp.route('/api/disagreement-explorer')
@api_login_required
@solo_mode_required
def api_disagreement_explorer():
    """Get disagreement explorer data with scatter plots and label breakdowns."""
    manager = get_solo_mode_manager()
    label_filter = request.args.get('label')

    try:
        data = manager.get_disagreement_explorer_data(label_filter=label_filter)
        return jsonify(data)
    except Exception as e:
        logger.error("Disagreement explorer failed: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/disagreement-timeline')
@api_login_required
@solo_mode_required
def api_disagreement_timeline():
    """Get temporal disagreement trend data."""
    manager = get_solo_mode_manager()
    bucket_size = request.args.get('bucket_size', 10, type=int)
    bucket_size = max(2, min(bucket_size, 100))

    try:
        data = manager.get_disagreement_timeline(bucket_size=bucket_size)
        return jsonify(data)
    except Exception as e:
        logger.error("Disagreement timeline failed: %s", traceback.format_exc())
        return jsonify({'error': 'An internal error occurred'}), 500


@solo_mode_bp.route('/api/gold')
@api_login_required
@solo_mode_required
def api_gold_status():
    """The gold set, and each prompt version's score against it."""
    return jsonify(get_solo_mode_manager().get_gold_status())


@solo_mode_bp.route('/api/gold/evaluate', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_gold_evaluate():
    """Score a prompt version (default: the current one) against the gold set."""
    manager = get_solo_mode_manager()
    data = request.get_json(silent=True) or {}
    version = data.get('prompt_version')
    try:
        job = manager.start_gold_evaluation(
            None if version in (None, '') else int(version))
    except (TypeError, ValueError) as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'job': job.to_dict()}), 202


@solo_mode_bp.route('/api/prompt/try', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_prompt_try():
    """Label a few unlabelled items with a prompt before the full run."""
    manager = get_solo_mode_manager()
    data = request.get_json(silent=True) or {}
    prompt_text = data.get('prompt')
    if prompt_text is not None and not str(prompt_text).strip():
        return jsonify({'error': 'The prompt is empty'}), 400
    try:
        job = manager.start_prompt_trial(int(data.get('n', 10)), prompt_text)
    except (TypeError, ValueError) as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'job': job.to_dict()}), 202


@solo_mode_bp.route('/api/sensitivity', methods=['POST'])
@api_login_required
@same_origin_required
@solo_mode_required
def api_sensitivity():
    """Label the same items under paraphrases of the prompt and compare."""
    data = request.get_json(silent=True) or {}
    try:
        job = get_solo_mode_manager().start_sensitivity_check(
            int(data.get('n_variants', 4)), int(data.get('n_items', 20)))
    except (TypeError, ValueError) as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'job': job.to_dict()}), 202


@solo_mode_bp.route('/api/sensitivity/latest')
@api_login_required
@solo_mode_required
def api_sensitivity_latest():
    """The most recent sensitivity check, or null."""
    return jsonify({'job': get_solo_mode_manager().get_latest_job('sensitivity')})


@solo_mode_bp.route('/api/jobs/<job_id>')
@api_login_required
@solo_mode_required
def api_job(job_id):
    """Progress and result of a gold evaluation or trial."""
    job = get_solo_mode_manager().get_job(job_id)
    if job is None:
        return jsonify({'error': 'No such job'}), 404
    return jsonify(job)


@solo_mode_bp.route('/api/export')
@admin_required
@solo_mode_required
def api_export():
    """Export all Solo Mode data."""
    manager = get_solo_mode_manager()

    # Serialize predictions to plain dicts
    predictions = manager.get_all_llm_predictions()
    serialized_predictions = {
        iid: {s: p.to_dict() for s, p in schemas.items()}
        for iid, schemas in predictions.items()
    }

    export_data = {
        'phase': manager.get_current_phase().name.lower(),
        'annotations': manager.get_all_annotations(),
        'llm_predictions': serialized_predictions,
        'disagreements': {
            'total': len(manager.disagreement_ids),
            'pending': len(manager.get_pending_disagreements()),
        },
        'agreement_metrics': manager.get_agreement_metrics().to_dict(),
        'prompt_history': [
            {
                'version': pv.version,
                'prompt': pv.prompt_text,
                'source': pv.created_by,
                'timestamp': pv.created_at.isoformat(),
            }
            for pv in manager.get_all_prompt_versions()
        ],
    }

    return jsonify(export_data)


@solo_mode_bp.route('/export/dataset')
@login_required
@solo_mode_required
def export_dataset():
    """Download the final dataset: one row per instance with the label to
    actually use downstream and where it came from (you, the LLM, agreed,
    or resolved after disagreement). Deliberately excludes calibration
    data (edge cases, contrast sets) and behavioral/event logs — those
    answer "did the process work", not "what's the data" — see
    potato/solo_mode/final_dataset.py."""
    manager = get_solo_mode_manager()
    csv_text = manager.get_final_dataset_csv()
    task_name = manager.app_config.get('annotation_task_name', 'solo-dataset')
    filename = f"{task_name}-final-dataset.csv"
    return Response(
        csv_text,
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@solo_mode_bp.route('/export/process')
@login_required
@solo_mode_required
def export_process():
    """Download the organized process-data bundle: metadata_behavioral.csv,
    validation_human.csv, validation_llm.csv, and cooperative.csv, zipped
    together. See potato/solo_mode/process_export.py for what each file
    contains and why they're kept separate."""
    manager = get_solo_mode_manager()
    zip_bytes = manager.get_process_export_zip()
    task_name = manager.app_config.get('annotation_task_name', 'solo-dataset')
    filename = f"{task_name}-process-data.zip"
    return Response(
        zip_bytes,
        mimetype='application/zip',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )
