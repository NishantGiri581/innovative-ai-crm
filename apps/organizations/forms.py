from django import forms

from .gst import GSTIN_FORMAT, SAC_FORMAT, STATE_NAMES
from .models import Branch, Business


class BusinessForm(forms.ModelForm):
    class Meta:
        model = Business
        fields = ["name", "vertical", "phone", "address", "gst_mode", "gstin", "gst_rate", "gst_sac"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def clean_gstin(self):
        gstin = self.cleaned_data["gstin"].upper()
        if gstin:
            GSTIN_FORMAT(gstin)
            if gstin[:2] not in STATE_NAMES:
                raise forms.ValidationError("The GSTIN must begin with a supported domestic state code.")
        return gstin

    def clean(self):
        data = super().clean()
        if data.get("gst_mode") == Business.GSTMode.GST:
            if not data.get("address"):
                self.add_error("address", "Enter the registered billing address.")
            if not data.get("gstin") and "gstin" not in self.errors:
                self.add_error("gstin", "Enter the seller GSTIN.")
            rate = data.get("gst_rate")
            if rate is None or not 0 < rate <= 100:
                self.add_error("gst_rate", "Enter a configured GST rate above zero and at most 100%.")
            try:
                SAC_FORMAT(data.get("gst_sac", ""))
            except forms.ValidationError as exc:
                self.add_error("gst_sac", exc)
        elif data.get("gst_mode") == Business.GSTMode.NONE and (
            data.get("gstin") or data.get("gst_sac") or data.get("gst_rate") is not None
        ):
            self.add_error("gst_mode", "Clear the GST registration, SAC and rate for unregistered billing.")
        return data


class BranchForm(forms.ModelForm):
    class Meta:
        model = Branch
        fields = ["name", "code", "phone", "address", "is_active"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def clean_code(self):
        code = self.cleaned_data["code"].lower()
        clash = Branch.objects.filter(code__iexact=code).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("Another branch already uses this code.")
        return code

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Branch.objects.filter(name__iexact=name).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("Another branch already uses this name.")
        return name
