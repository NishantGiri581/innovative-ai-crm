from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm
from django.db.models import Q

from apps.organizations.models import Branch

from .models import User


class CRMAuthenticationForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Incorrect username or password.",
        "inactive": "This account is disabled. Please contact the business owner.",
    }

    def clean_username(self):
        return self.cleaned_data["username"].strip().lower()


class ForgotPasswordForm(forms.Form):
    username = forms.CharField(label="Username")

    def clean_username(self):
        return self.cleaned_data["username"].strip().lower()


class ResetWithCodeForm(forms.Form):
    code = forms.CharField(
        label="OTP code",
        max_length=6,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}),
    )
    new_password1 = forms.CharField(
        label="New password", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )
    new_password2 = forms.CharField(
        label="Confirm new password", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_code(self):
        return self.cleaned_data["code"].strip()

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("new_password1"), cleaned.get("new_password2")
        if p1 and p2 and p1 != p2:
            self.add_error("new_password2", "The two passwords do not match.")
        if p1:
            try:
                password_validation.validate_password(p1, self.user)
            except forms.ValidationError as exc:
                self.add_error("new_password1", exc)
        return cleaned


class _StaffFieldsMixin:
    def _setup_branches(self, include_ids=(), allowed_ids=None):
        self.fields["branches"].widget = forms.CheckboxSelectMultiple()
        branches = Branch.objects.filter(Q(is_active=True) | Q(pk__in=list(include_ids)))
        if allowed_ids is not None:
            branches = branches.filter(pk__in=allowed_ids)
        self.fields["branches"].queryset = branches
        self.fields[
            "branches"
        ].help_text = "Managers see records in these branches. Sales staff work in these branches."
        self.fields["branches"].required = False

    def _clean_role_branches(self, cleaned):
        role = cleaned.get("role")
        branches = cleaned.get("branches")
        if role in (User.Role.MANAGER, User.Role.SALES) and not branches:
            self.add_error("branches", "Select at least one branch for a Manager or Sales Staff account.")
        if role == User.Role.OWNER:
            # Owners always see every branch; branch assignment is not used.
            cleaned["branches"] = Branch.objects.none()
        return cleaned


class StaffCreateForm(_StaffFieldsMixin, forms.ModelForm):
    password1 = forms.CharField(
        label="Temporary password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="The staff member must change it at first login.",
    )
    password2 = forms.CharField(
        label="Confirm temporary password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "phone", "email", "role", "branches"]

    def __init__(self, *args, acting_user, **kwargs):
        super().__init__(*args, **kwargs)
        self.acting_user = acting_user
        self.fields["first_name"].required = True
        if acting_user.is_owner:
            self.fields["role"].choices = [
                ("", "Select a role"),
                (User.Role.MANAGER, User.Role.MANAGER.label),
                (User.Role.SALES, User.Role.SALES.label),
            ]
            self._setup_branches()
        else:
            branch_ids = acting_user.branches.values_list("pk", flat=True)
            self.fields["role"].choices = [(User.Role.SALES, User.Role.SALES.label)]
            self.fields["role"].initial = User.Role.SALES
            self._setup_branches(allowed_ids=branch_ids)

    def clean_username(self):
        username = self.cleaned_data["username"].strip().lower()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("This username is already taken.")
        return username

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords do not match.")
        if p1:
            candidate = User(
                username=cleaned.get("username", ""),
                first_name=cleaned.get("first_name", ""),
                last_name=cleaned.get("last_name", ""),
                email=cleaned.get("email", ""),
            )
            try:
                password_validation.validate_password(p1, candidate)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return self._clean_role_branches(cleaned)

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        user.must_change_password = True
        if commit:
            user.save()
            self.save_m2m()
        return user


class StaffUpdateForm(_StaffFieldsMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone", "email", "role", "branches", "is_active"]
        labels = {"is_active": "Account active (can log in)"}

    def __init__(self, *args, acting_user, **kwargs):
        super().__init__(*args, **kwargs)
        self.acting_user = acting_user
        self.fields["first_name"].required = True
        if self.instance.role == User.Role.OWNER:
            self.initial["first_name"] = self.instance.display_first_name
        self._setup_branches(include_ids=self.instance.branches.values_list("pk", flat=True))

    def clean(self):
        cleaned = super().clean()
        target = self.instance
        new_role = cleaned.get("role", target.role)
        new_active = cleaned.get("is_active", target.is_active)
        loses_owner = target.role == User.Role.OWNER and (new_role != User.Role.OWNER or not new_active)
        if loses_owner:
            if target.pk == self.acting_user.pk:
                raise forms.ValidationError(
                    "You cannot remove your own Owner access or deactivate yourself. Ask another owner."
                )
            other_owners = User.objects.filter(role=User.Role.OWNER, is_active=True).exclude(pk=target.pk)
            if not other_owners.exists():
                raise forms.ValidationError("The business must keep at least one active Owner.")
        return self._clean_role_branches(cleaned)
