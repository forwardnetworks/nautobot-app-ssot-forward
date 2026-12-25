"""The Forward panel on Nautobot's Device and Location pages."""

from __future__ import annotations

from nautobot.apps.ui import Panel, SectionChoices, TemplateExtension

from .integrations.forward.managed import is_managed
from .views import forward_panel_context


class ForwardSyncPanel(Panel):
    """Shown only on objects carrying the sync's ownership mark."""

    def should_render(self, context):
        return is_managed(context.get("object")) and super().should_render(context)

    def get_extra_context(self, context):
        return {
            **super().get_extra_context(context),
            **forward_panel_context(context["request"].user),
        }


def _panel() -> ForwardSyncPanel:
    return ForwardSyncPanel(
        label="Forward",
        section=SectionChoices.RIGHT_HALF,
        weight=150,
        body_content_template_path="forward_nautobot/inc/sync_panel.html",
    )


class ForwardDevicePanel(TemplateExtension):
    model = "dcim.device"
    object_detail_panels = (_panel(),)


class ForwardLocationPanel(TemplateExtension):
    model = "dcim.location"
    object_detail_panels = (_panel(),)


template_extensions = (ForwardDevicePanel, ForwardLocationPanel)
