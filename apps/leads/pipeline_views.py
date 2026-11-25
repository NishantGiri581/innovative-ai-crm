"""Owner-only pipeline configuration: enable presets, rename/reorder/add/deactivate stages."""

from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import owner_required
from apps.audit.services import record_event

from . import presets, services
from .models import Lead, Pipeline, Stage


class StageEditForm(forms.ModelForm):
    class Meta:
        model = Stage
        fields = ["name", "position", "is_active"]
        widgets = {"position": forms.NumberInput(attrs={"min": "0", "max": "999", "class": "narrow"})}

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())


class NewStageForm(forms.Form):
    name = forms.CharField(max_length=60, label="New stage name")


@owner_required
def pipeline_list(request):
    pipelines = Pipeline.objects.annotate(open_leads=Count("leads", filter=Q(leads__status=Lead.Status.OPEN))).order_by(
        "-is_default", "name"
    )
    enabled = {p.preset for p in pipelines}
    available = [
        (key, data["name"], Pipeline.Preset(key).label) for key, data in presets.PRESETS.items() if key not in enabled
    ]
    return render(request, "leads/pipeline_list.html", {"pipelines": pipelines, "available": available})


@owner_required
@require_POST
def pipeline_enable_preset(request):
    preset = request.POST.get("preset", "")
    if preset not in presets.PRESETS:
        messages.error(request, "Unknown preset.")
        return redirect("leads:pipelines")
    with transaction.atomic():
        pipeline = services.enable_preset(preset)
        record_event(request, "pipeline.enabled", target=pipeline, changes={"preset": [None, preset]})
    messages.success(request, f"“{pipeline.name}” pipeline enabled.")
    return redirect("leads:pipeline_detail", pk=pipeline.pk)


@owner_required
def pipeline_detail(request, pk):
    pipeline = get_object_or_404(Pipeline, pk=pk)
    stages = pipeline.stages.annotate(open_leads=Count("leads", filter=Q(leads__status=Lead.Status.OPEN))).order_by(
        "position", "id"
    )
    rows = [(s, StageEditForm(instance=s, prefix=f"s{s.pk}")) for s in stages]
    return render(
        request, "leads/pipeline_detail.html", {"pipeline": pipeline, "rows": rows, "new_stage_form": NewStageForm()}
    )


@owner_required
@require_POST
def stage_update(request, pk, stage_pk):
    pipeline = get_object_or_404(Pipeline, pk=pk)
    with transaction.atomic():
        # Lock the pipeline and all its stages: checks below look at sibling stages, and moves/creates
        # hold share locks on stages, so a switch-off cannot interleave with them.
        Pipeline.objects.select_for_update().get(pk=pipeline.pk)
        siblings = list(pipeline.stages.select_for_update().order_by("position", "id"))
        stage = next((s for s in siblings if s.pk == stage_pk), None)
        if stage is None:
            raise Http404
        before = {"name": stage.name, "position": stage.position, "is_active": stage.is_active}
        form = StageEditForm(request.POST, instance=stage, prefix=f"s{stage.pk}")
        if not form.is_valid():
            messages.error(request, "Check the stage name and position.")
            return redirect("leads:pipeline_detail", pk=pk)
        position = form.cleaned_data["position"]
        if stage.kind != Stage.Kind.OPEN and position != before["position"]:
            messages.error(request, "Won and Lost stages keep their place at the end of the pipeline.")
            return redirect("leads:pipeline_detail", pk=pk)
        others = [s for s in siblings if s.pk != stage.pk]
        if any(s.position == position for s in others):
            messages.error(request, "Another stage already uses that order number. Choose a different number.")
            return redirect("leads:pipeline_detail", pk=pk)
        first_closed = min((s.position for s in others if s.kind != Stage.Kind.OPEN), default=None)
        if stage.kind == Stage.Kind.OPEN and first_closed is not None and position >= first_closed:
            messages.error(request, f"Open stages must come before the Won/Lost stages (order below {first_closed}).")
            return redirect("leads:pipeline_detail", pk=pk)
        if before["is_active"] and not form.cleaned_data["is_active"]:
            if stage.kind != Stage.Kind.OPEN:
                messages.error(request, "Won and Lost stages cannot be switched off.")
                return redirect("leads:pipeline_detail", pk=pk)
            open_count = stage.leads.filter(status=Lead.Status.OPEN).count()
            if open_count:
                messages.error(request, f"Move the {open_count} open enquiries out of “{stage.name}” first.")
                return redirect("leads:pipeline_detail", pk=pk)
            if not any(s.kind == Stage.Kind.OPEN and s.is_active for s in others):
                messages.error(request, "A pipeline needs at least one active open stage.")
                return redirect("leads:pipeline_detail", pk=pk)
        form.save()
        changes = {k: [v, getattr(stage, k)] for k, v in before.items() if getattr(stage, k) != v}
        if changes:
            record_event(
                request, "pipeline.stage_updated", target=pipeline, changes={"stage": [None, stage.key], **changes}
            )
    messages.success(request, "Stage saved.")
    return redirect("leads:pipeline_detail", pk=pk)


@owner_required
@require_POST
def stage_add(request, pk):
    pipeline = get_object_or_404(Pipeline, pk=pk)
    form = NewStageForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            stage = services.add_stage(pipeline, form.cleaned_data["name"].strip())
            record_event(request, "pipeline.stage_added", target=pipeline, changes={"stage": [None, stage.name]})
        messages.success(request, f"Stage “{stage.name}” added.")
    else:
        messages.error(request, "Enter a stage name (max 60 characters).")
    return redirect("leads:pipeline_detail", pk=pk)


@owner_required
@require_POST
def pipeline_set_default(request, pk):
    pipeline = get_object_or_404(Pipeline, pk=pk)
    with transaction.atomic():
        services.set_default_pipeline(pipeline)
        record_event(request, "pipeline.default_changed", target=pipeline)
    messages.success(request, f"New enquiries now use “{pipeline.name}” by default.")
    return redirect("leads:pipelines")


@owner_required
@require_POST
def pipeline_toggle_active(request, pk):
    get_object_or_404(Pipeline, pk=pk)
    with transaction.atomic():
        list(Pipeline.objects.select_for_update().order_by("pk"))  # same lock order as set_default_pipeline
        pipeline = Pipeline.objects.get(pk=pk)
        if pipeline.is_default and pipeline.is_active:
            messages.error(request, "Choose another default pipeline before switching this one off.")
            return redirect("leads:pipelines")
        pipeline.is_active = not pipeline.is_active
        pipeline.save(update_fields=["is_active"])
        record_event(
            request,
            "pipeline.updated",
            target=pipeline,
            changes={"is_active": [not pipeline.is_active, pipeline.is_active]},
        )
    state = "switched on" if pipeline.is_active else "switched off (existing enquiries are kept)"
    messages.success(request, f"“{pipeline.name}” {state}.")
    return redirect("leads:pipelines")
