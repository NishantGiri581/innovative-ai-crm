from django import forms

from .models import Branch, Business


class BusinessForm(forms.ModelForm):
    class Meta:
        model = Business
        fields = ["name", "vertical", "phone", "address"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}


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
