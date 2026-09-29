# Copyright 2012 United States Government as represented by the
# Administrator of the National Aeronautics and Space Administration.
# All Rights Reserved.
#
# Copyright 2012 Nebula, Inc.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""
Views for managing images.
"""

import re

from django.conf import settings
from django.core import validators
from django.forms import ValidationError
from django.forms.widgets import HiddenInput
from django.template import defaultfilters
from django.template.loader import get_template
from django.utils.translation import gettext_lazy as _

from horizon import exceptions
from horizon import forms
from horizon import messages

from openstack_dashboard import api
from openstack_dashboard import policy


IMAGE_BACKEND_SETTINGS = settings.OPENSTACK_IMAGE_BACKEND
IMAGE_FORMAT_CHOICES = IMAGE_BACKEND_SETTINGS['image_formats']
IMAGE_RO_PROPERTIES = {
    'direct_url',
    'os_hash_algo',
    'os_hash_value',
    'stores',
    'os_hidden',
}

# Array metadata is stored as "<operator> value-1,value-2".  The operator
# selector is rendered next to the multiselect widget and submitted as a
# separate field with this prefix so it is not mistaken for metadata.
MULTI_OPERATOR_PREFIX = '__operator__'
DEFAULT_MULTI_OPERATOR = '<in>'


def split_multiselect_value(value):
    """Split an array metadata value into its operator and values.

    Glance stores array metadata as ``"<operator> value-1,value-2"``.  Older
    images (and hand-crafted values) may not have the operator prefix, so an
    unprefixed value is treated as a plain comma-separated list.
    """
    if isinstance(value, (list, tuple)):
        return None, list(value)

    if value is None:
        return None, []

    value = str(value)
    match = re.match(r'^(<[^>]+>)\s+(.*)$', value)
    if match:
        return match.group(1), [v for v in match.group(2).split(',') if v]

    return None, [v for v in value.split(',') if v]


def enum_choices_with_value(choices, value):
    """Return enum choices with an existing value added if necessary.

    An unset optional enum gets an empty choice first, matching the empty
    option AngularJS adds to a required select with no selected value.
    """
    choices = list(choices)
    if value in (None, ''):
        if '' not in choices:
            choices.insert(0, '')
    elif value not in choices:
        choices.append(value)
    return choices


def _metadata_sort_key(value):
    return (value or '').casefold()


def sort_metadata_namespaces(namespaces):
    """Sort metadata definitions like the AngularJS metadata tree.

    Namespaces are sorted by display name, and their properties and objects
    are sorted together by label.  Properties of each object are sorted too.
    """
    result = []
    for namespace in namespaces:
        namespace = dict(namespace)
        children = []
        for name, info in (namespace.get('properties') or {}).items():
            children.append({
                'kind': 'property',
                'name': name,
                'property': info,
                'sort_key': _metadata_sort_key(info.get('title') or name),
            })
        for obj in namespace.get('objects') or []:
            obj = dict(obj)
            obj['properties'] = dict(sorted(
                (obj.get('properties') or {}).items(),
                key=lambda item: _metadata_sort_key(
                    item[1].get('title') or item[0]),
            ))
            children.append({
                'kind': 'object',
                'name': obj.get('name', ''),
                'object': obj,
                'sort_key': _metadata_sort_key(obj.get('name')),
            })
        children.sort(key=lambda child: child['sort_key'])
        namespace['children'] = children
        result.append(namespace)
    result.sort(key=lambda ns: _metadata_sort_key(
        ns.get('display_name') or ns.get('namespace')))
    return result


class ImageURLField(forms.URLField):
    default_validators = [validators.URLValidator(schemes=["http", "https"])]


if api.glance.get_image_upload_mode() == 'direct':
    FileField = forms.ExternalFileField

    class CreateParent(forms.SelfHandlingForm,
                       metaclass=forms.ExternalUploadMeta):
        pass
else:
    FileField = forms.FileField
    CreateParent = forms.SelfHandlingForm


class CreateImageForm(CreateParent):
    name = forms.CharField(max_length=255, label=_("Name"))
    description = forms.CharField(
        max_length=255,
        widget=forms.Textarea(attrs={'rows': 4}),
        label=_("Description"),
        required=False)
    source_type = forms.ChoiceField(
        label=_('Image Source'),
        required=False,
        choices=[('url', _('Image Location')),
                 ('file', _('Image File'))],
        widget=forms.ThemableSelectWidget(attrs={
            'class': 'switchable',
            'data-slug': 'source'}))
    image_url_attrs = {
        'class': 'switched',
        'data-switch-on': 'source',
        'data-source-url': _('Image Location'),
        'ng-model': 'ctrl.copyFrom',
        'ng-change': 'ctrl.selectImageFormat(ctrl.copyFrom)',
        'placeholder': 'http://example.com/image.img'
    }
    image_url = ImageURLField(label=_("Image Location"),
                              help_text=_("An external (HTTP/HTTPS) URL to "
                                          "load the image from."),
                              widget=forms.TextInput(attrs=image_url_attrs),
                              required=False)
    image_attrs = {
        'class': 'switched',
        'data-switch-on': 'source',
        'data-source-file': _('Image File'),
        'ng-model': 'ctrl.imageFile',
        'ng-change': 'ctrl.selectImageFormat(ctrl.imageFile.name)',
        'image-file-on-change': None
    }
    image_file = FileField(label=_("Image File"),
                           help_text=_("A local image to upload."),
                           widget=forms.FileInput(attrs=image_attrs),
                           required=False)
    kernel = forms.ChoiceField(
        label=_('Kernel'),
        required=False,
        widget=forms.ThemableSelectWidget(
            transform=lambda x: "%s (%s)" % (
                x.name, defaultfilters.filesizeformat(x.size))))
    ramdisk = forms.ChoiceField(
        label=_('Ramdisk'),
        required=False,
        widget=forms.ThemableSelectWidget(
            transform=lambda x: "%s (%s)" % (
                x.name, defaultfilters.filesizeformat(x.size))))
    disk_format = forms.ChoiceField(label=_('Format'),
                                    choices=[],
                                    widget=forms.ThemableSelectWidget(attrs={
                                        'class': 'switchable',
                                        'ng-model': 'ctrl.diskFormat'}))
    architecture = forms.CharField(
        max_length=255,
        label=_("Architecture"),
        help_text=_('CPU architecture of the image.'),
        required=False)
    min_disk = forms.IntegerField(
        label=_("Minimum Disk (GB)"),
        min_value=0,
        help_text=_('The minimum disk size required to boot the image. '
                    'If unspecified, this value defaults to 0 (no minimum).'),
        required=False)
    min_ram = forms.IntegerField(
        label=_("Minimum RAM (MB)"),
        min_value=0,
        help_text=_('The minimum memory size required to boot the image. '
                    'If unspecified, this value defaults to 0 (no minimum).'),
        required=False)
    is_copying = forms.BooleanField(
        label=_("Copy Data"), initial=True, required=False,
        help_text=_('Specify this option to copy image data to the image '
                    'service. If unspecified, image data will be used in its '
                    'current location.'),
        widget=forms.CheckboxInput(attrs={
            'class': 'switched',
            'data-source-url': _('Image Location'),
            'data-switch-on': 'source'}))
    is_public = forms.BooleanField(
        label=_("Public"),
        help_text=_('Make the image visible across projects.'),
        required=False)
    protected = forms.BooleanField(
        label=_("Protected"),
        help_text=_('Prevent the deletion of the image.'),
        required=False)

    def __init__(self, request, *args, **kwargs):
        super().__init__(request, *args, **kwargs)

        if (api.glance.get_image_upload_mode() == 'off' or
                not policy.check((("image", "upload_image"),), request)):
            self._hide_file_source_type()
        if not policy.check((("image", "set_image_location"),), request):
            self._hide_url_source_type()

        # GlanceV2 feature removals
        if api.glance.VERSIONS.active >= 2:
            # NOTE: GlanceV2 doesn't support copy-from feature, sorry!
            self._hide_is_copying()
            if not settings.IMAGES_ALLOW_LOCATION:
                self._hide_url_source_type()
                if (api.glance.get_image_upload_mode() == 'off' or not
                        policy.check((("image", "upload_image"),), request)):
                    # Neither setting a location nor uploading image data is
                    # allowed, so throw an error.
                    msg = _('The current Horizon settings indicate no valid '
                            'image creation methods are available. Providing '
                            'an image location and/or uploading from the '
                            'local file system must be allowed to support '
                            'image creation.')
                    messages.error(request, msg)
                    raise ValidationError(msg)
        if not policy.check((("image", "publicize_image"),), request):
            self._hide_is_public()

        self.fields['disk_format'].choices = \
            api.glance.get_image_formats(request)

        try:
            kernel_images = api.glance.image_list_detailed(
                request, filters={'disk_format': 'aki'})[0]
        except Exception:
            kernel_images = []
            msg = _('Unable to retrieve image list.')
            messages.error(request, msg)

        if kernel_images:
            choices = [('', _("Choose an image"))]
            for image in kernel_images:
                choices.append((image.id, image))
            self.fields['kernel'].choices = choices
        else:
            del self.fields['kernel']

        try:
            ramdisk_images = api.glance.image_list_detailed(
                request, filters={'disk_format': 'ari'})[0]
        except Exception:
            ramdisk_images = []
            msg = _('Unable to retrieve image list.')
            messages.error(request, msg)

        if ramdisk_images:
            choices = [('', _("Choose an image"))]
            for image in ramdisk_images:
                choices.append((image.id, image))
            self.fields['ramdisk'].choices = choices
        else:
            del self.fields['ramdisk']

    def _hide_file_source_type(self):
        self.fields['image_file'].widget = HiddenInput()
        source_type = self.fields['source_type']
        source_type.choices = [choice for choice in source_type.choices
                               if choice[0] != 'file']
        if len(source_type.choices) == 1:
            source_type.widget = HiddenInput()

    def _hide_url_source_type(self):
        self.fields['image_url'].widget = HiddenInput()
        source_type = self.fields['source_type']
        source_type.choices = [choice for choice in source_type.choices
                               if choice[0] != 'url']
        if len(source_type.choices) == 1:
            source_type.widget = HiddenInput()

    def _hide_is_public(self):
        self.fields['is_public'].widget = HiddenInput()
        self.fields['is_public'].initial = False

    def _hide_is_copying(self):
        self.fields['is_copying'].widget = HiddenInput()
        self.fields['is_copying'].initial = False

    def clean(self):
        data = super().clean()

        # The image_file key can be missing based on particular upload
        # conditions. Code defensively for it here...
        source_type = data.get('source_type', None)
        image_file = data.get('image_file', None)
        image_url = data.get('image_url', None)

        if not image_url and not image_file:
            msg = _("An image file or an external location must be specified.")
            if source_type == 'file':
                error_msg = {'image_file': [msg, ]}
            else:
                error_msg = {'image_url': [msg, ]}
            raise ValidationError(error_msg)

        return data

    def handle(self, request, data):
        meta = api.glance.create_image_metadata(data)

        # Add image source file or URL to metadata
        if (api.glance.get_image_upload_mode() != 'off' and
                policy.check((("image", "upload_image"),), request) and
                data.get('image_file', None)):
            meta['data'] = data['image_file']
        elif data.get('is_copying'):
            meta['copy_from'] = data['image_url']
        else:
            meta['location'] = data['image_url']

        try:
            image = api.glance.image_create(request, **meta)
            messages.info(request,
                          _('Your image %s has been queued for creation.') %
                          meta['name'])
            return image
        except Exception as e:
            msg = _('Unable to create new image')
            # TODO(nikunj2512): Fix this once it is fixed in glance client
            if hasattr(e, 'code') and e.code == 400:
                if "Invalid disk format" in e.details:
                    msg = _('Unable to create new image: Invalid disk format '
                            '%s for image.') % meta['disk_format']
                elif "Image name too long" in e.details:
                    msg = _('Unable to create new image: Image name too long.')
                elif "not supported" in e.details:
                    msg = _('Unable to create new image: URL scheme not '
                            'supported.')

            exceptions.handle(request, msg)

            return False


class UpdateImageForm(forms.SelfHandlingForm):
    image_id = forms.CharField(widget=forms.HiddenInput())
    name = forms.CharField(max_length=255, label=_("Name"))
    description = forms.CharField(
        max_length=255,
        widget=forms.Textarea(attrs={'rows': 4}),
        label=_("Description"),
        required=False)
    kernel = forms.ChoiceField(
        label=_('Kernel'),
        required=False,
        widget=forms.ThemableSelectWidget(
            transform=lambda x: "%s (%s)" % (
                x.name, defaultfilters.filesizeformat(x.size))))
    ramdisk = forms.ChoiceField(
        label=_('Ramdisk'),
        required=False,
        widget=forms.ThemableSelectWidget(
            transform=lambda x: "%s (%s)" % (
                x.name, defaultfilters.filesizeformat(x.size))))
    architecture = forms.CharField(
        label=_("Architecture"),
        required=False,
        widget=forms.TextInput(attrs={'readonly': 'readonly'}),
    )
    disk_format = forms.ThemableChoiceField(
        label=_("Format"),
    )
    min_disk = forms.IntegerField(
        label=_("Minimum Disk (GB)"),
        min_value=0,
        help_text=_('The minimum disk size required to boot the image. '
                    'If unspecified, this value defaults to 0 (no minimum).'),
        required=False)
    min_ram = forms.IntegerField(
        label=_("Minimum RAM (MB)"),
        min_value=0,
        help_text=_('The minimum memory size required to boot the image. '
                    'If unspecified, this value defaults to 0 (no minimum).'),
        required=False)
    is_public = forms.BooleanField(label=_("Public"), required=False)
    protected = forms.BooleanField(label=_("Protected"), required=False)

    def __init__(self, request, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        self.fields['disk_format'].choices = [(value, name) for value,
                                              name in IMAGE_FORMAT_CHOICES
                                              if value]
        if not policy.check((("image", "publicize_image"),), request):
            self.fields['is_public'].widget = forms.CheckboxInput(
                attrs={'readonly': 'readonly', 'disabled': 'disabled'})
            self.fields['is_public'].help_text = _(
                'Non admin users are not allowed to make images public.')

        # Populate kernel choices
        try:
            kernel_images = api.glance.image_list_detailed(
                request, filters={'disk_format': 'aki'})[0]
        except Exception:
            kernel_images = []
            messages.error(request, _('Unable to retrieve image list.'))

        if kernel_images:
            choices = [('', _("Choose an image"))]
            for image in kernel_images:
                choices.append((image.id, image))
            current = self.initial.get('kernel')
            if current and current not in [choice[0] for choice in choices]:
                choices.append((current, current))
            self.fields['kernel'].choices = choices
        else:
            current = self.initial.get('kernel')
            self.fields['kernel'].choices = (
                [(current, current)] if current else [])
            self.fields['kernel'].widget = forms.TextInput(
                attrs={'readonly': 'readonly'})

        # Populate ramdisk choices
        try:
            ramdisk_images = api.glance.image_list_detailed(
                request, filters={'disk_format': 'ari'})[0]
        except Exception:
            ramdisk_images = []
            messages.error(request, _('Unable to retrieve image list.'))

        if ramdisk_images:
            choices = [('', _("Choose an image"))]
            for image in ramdisk_images:
                choices.append((image.id, image))
            current = self.initial.get('ramdisk')
            if current and current not in [choice[0] for choice in choices]:
                choices.append((current, current))
            self.fields['ramdisk'].choices = choices
        else:
            current = self.initial.get('ramdisk')
            self.fields['ramdisk'].choices = (
                [(current, current)] if current else [])
            self.fields['ramdisk'].widget = forms.TextInput(
                attrs={'readonly': 'readonly'})

    def handle(self, request, data):
        image_id = data['image_id']
        error_updating = _('Unable to update image "%s".')
        meta = api.glance.create_image_metadata(data)
        remove_props = []
        if not data.get('kernel'):
            remove_props.append('kernel_id')
        if not data.get('ramdisk'):
            remove_props.append('ramdisk_id')

        try:
            image = api.glance.image_update_properties(
                request, image_id, remove_props=remove_props, **meta)
            messages.success(request, _('Image was successfully updated.'))
            return image
        except Exception:
            exceptions.handle(request, error_updating % image_id)


class MetaPlainWidget(forms.widgets.Widget):
    template = 'project/images/images/meta_plain_widget.html'

    def __init__(self, info, breadcrumb, initial, readonly=False):
        self.info = info
        self.breadcrumb = breadcrumb
        self.initial = initial
        self.disabled = initial is None
        self.readonly = readonly
        super().__init__()

    def get_context_data(self, name, value, attrs):
        attrs = self.build_attrs(attrs)
        id = attrs.pop('id', 'id_%s' % name)
        context = {
            'name': name,
            'value': value,
            'id': id,
            'info': self.info,
            'breadcrumb': self.breadcrumb,
            'initial': self.initial,
            'disabled': self.disabled,
            'readonly': self.readonly,
        }
        return context

    def render(self, name, value, attrs=None, renderer=None):
        template = get_template(self.template)
        return template.render(self.get_context_data(name, value, attrs))


class MetaNumberWidget(MetaPlainWidget):
    template = 'project/images/images/meta_number_widget.html'


class MetaMultiWidget(MetaPlainWidget):
    template = 'project/images/images/meta_multi_widget.html'

    def __init__(self, info, breadcrumb, initial, *args, **kwargs):
        super().__init__(info, breadcrumb, initial, *args, **kwargs)
        self.operators = list(
            info.get('operators') or [DEFAULT_MULTI_OPERATOR])
        operator, _values = split_multiselect_value(initial)
        if operator and operator not in self.operators:
            # Keep operators that were set by an older metadata definition.
            self.operators.append(operator)
        self.operator = operator or self.operators[0]

    def set_operator(self, operator):
        """Select an operator from the submitted form data, if valid."""
        if operator in self.operators:
            self.operator = operator

    def value_from_datadict(self, data, files, name):
        # A plain Widget returns only a single value, but the field is a
        # MultipleChoiceField and needs all submitted values.
        if hasattr(data, 'getlist'):
            return data.getlist(name)
        value = data.get(name)
        if isinstance(value, (list, tuple)):
            return list(value)
        return [value] if value else []

    def get_context_data(self, name, value, attrs):
        context = super().get_context_data(name, value, attrs)
        item_info = self.info.get('items') or {}
        choices = sorted(item_info.get('enum') or self.info.get('enum') or [])
        if isinstance(value, str):
            _operator, values = split_multiselect_value(value)
        else:
            values = value or []
        for option in values:
            if option not in choices:
                choices.append(option)
        context['choices'] = choices
        context['value'] = values
        context['operators'] = self.operators
        context['operator'] = self.operator
        context['operator_name'] = MULTI_OPERATOR_PREFIX + name
        return context


class MetaDropdownWidget(MetaPlainWidget):
    template = 'project/images/images/meta_dropdown_widget.html'

    def get_context_data(self, name, value, attrs):
        context = super().get_context_data(name, value, attrs)
        choices = enum_choices_with_value(
            self.info.get('enum') or [], value)
        if value is None:
            # Let the user leave an optional enum property unset.
            value = ''
        context['choices'] = choices
        context['value'] = value
        return context


class MetaBooleanWidget(MetaPlainWidget):
    template = 'project/images/images/meta_boolean_widget.html'

    def get_context_data(self, name, value, attrs):
        context = super().get_context_data(name, value, attrs)
        if value is None:
            value = 'false'
        elif isinstance(value, bool):
            value = 'true' if value else 'false'
        else:
            value = str(value).lower()
            if value not in ('true', 'false'):
                value = 'false'
        context['value'] = value
        return context


class ImageMetadataForm(forms.SelfHandlingForm):
    image_id = forms.CharField(widget=forms.HiddenInput())

    def __init__(self, request, namespaces, initial, *args, **kwargs):
        initial = dict(initial or {})
        super().__init__(request, *args, initial=initial, **kwargs)
        for namespace in namespaces:
            namespace_label = (
                namespace.get('display_name') or namespace['namespace'])
            for name, info in namespace.get('properties', {}).items():
                title = info.get('title') or name
                field = self.get_field(
                    info,
                    " \u203A ".join((namespace_label, title)),
                    initial.get(name),
                    readonly=name in IMAGE_RO_PROPERTIES,
                )
                self._add_field(name, field, initial.get(name))
            for obj in namespace.get('objects', []):
                for name, info in obj.get('properties', {}).items():
                    title = info.get('title') or name
                    field = self.get_field(
                        info,
                        " \u203A ".join((
                            namespace_label,
                            obj['name'],
                            title,
                        )),
                        initial.get(name),
                        readonly=name in IMAGE_RO_PROPERTIES,
                    )
                    self._add_field(name, field, initial.get(name))
        # Add any custom fields that were there initially.
        for name, value in initial.items():
            if name in self.fields:
                continue
            field = self.get_field(
                {'type': 'string'},
                name,
                initial.get(name),
                readonly=name in IMAGE_RO_PROPERTIES,
            )
            self._add_field(name, field, initial.get(name))
        # Add any custom fields that were added by user
        for name, values in request.POST.items():
            if name in self.fields:
                continue
            if name == 'csrfmiddlewaretoken':
                continue
            if name.startswith(MULTI_OPERATOR_PREFIX):
                # The operator select belongs to a multiselect field.
                continue
            field = self.get_field(
                {'type': 'string'},
                name,
                None,
                readonly=name in IMAGE_RO_PROPERTIES,
            )
            self.fields[name] = field
        # Enabled the fields that the user submitted
        if request.POST:
            for name, field in self.fields.items():
                field.disabled = name not in request.POST
                field.widget.disabled = field.disabled
                if isinstance(field.widget, MetaMultiWidget):
                    field.widget.set_operator(
                        request.POST.get(MULTI_OPERATOR_PREFIX + name))
        # The AngularJS metadata tree sorts the existing metadata by
        # property name.
        self.order_fields(sorted(self.fields, key=_metadata_sort_key))

    def _add_field(self, name, field, initial):
        self.fields[name] = field
        info = field.widget.info
        default = info.get('default')
        if isinstance(field.widget, MetaMultiWidget):
            # A MultipleChoiceField expects a list of selected values.  The
            # raw image property contains the operator and a comma-separated
            # list, so separate them here.
            if initial is not None:
                _operator, values = split_multiselect_value(initial)
                self.initial[name] = values
            elif default is not None:
                operator, values = split_multiselect_value(default)
                field.initial = values
                if operator:
                    field.widget.set_operator(operator)
        elif isinstance(field.widget, MetaBooleanWidget):
            # Boolean fields use lowercase "true"/"false" choices.  Normalize
            # the initial value so disabled fields also pass validation.
            value = initial if initial is not None else default
            if value is not None:
                normalized = (
                    'true' if str(value).lower() == 'true' else 'false')
                if initial is not None:
                    self.initial[name] = normalized
                else:
                    field.initial = normalized
        elif initial is None and default is not None:
            # Match the AngularJS metadata tree, which shows the metadata
            # definition's default value when a property is added.
            field.initial = default

    def get_field(self, info, breadcrumb, initial, readonly=False):
        """Creates the correct kind of field for the given property."""

        property_type = info.get('type', 'string')
        field = forms.CharField
        args = {}
        if property_type == 'boolean' or isinstance(initial, bool):
            field = forms.TypedChoiceField
            widget = MetaBooleanWidget(
                info, breadcrumb, initial, readonly=readonly)
            args.update(
                choices=[('true', _("true")), ('false', _("false"))],
                empty_value='false',
                coerce=lambda x: (
                    'true' if str(x).lower() == 'true' else 'false'),
            )
        elif property_type == 'integer' or isinstance(initial, int):
            widget = MetaNumberWidget(
                info, breadcrumb, initial, readonly=readonly)
        elif property_type == 'array':
            item_info = info.get('items') or {}
            choices = sorted(
                item_info.get('enum') or info.get('enum') or [])
            if choices:
                # Keep values that are already set on the image even if the
                # metadata definition no longer lists them.
                _operator, values = split_multiselect_value(initial)
                for value in values:
                    if value not in choices:
                        choices.append(value)
                args['choices'] = [(choice, choice) for choice in choices]
                field = forms.MultipleChoiceField
                widget = MetaMultiWidget(
                    info, breadcrumb, initial, readonly=readonly)
            else:
                widget = MetaPlainWidget(
                    info, breadcrumb, initial, readonly=readonly)
        elif info.get('enum'):
            choices = enum_choices_with_value(info['enum'], initial)
            args['choices'] = [(choice, choice) for choice in choices]
            field = forms.ChoiceField
            widget = MetaDropdownWidget(
                info, breadcrumb, initial, readonly=readonly)
        else:
            widget = MetaPlainWidget(
                info, breadcrumb, initial, readonly=readonly)
        return field(widget=widget, required=False, **args)

    def _clean_fields(self):
        # Fields that were not submitted are disabled and their values are
        # never saved.  Django would validate their initial values instead,
        # which fails for metadata definitions whose default is not one of
        # their enum values.
        disabled = [field for field in self.fields.values() if field.disabled]
        for field in disabled:
            field.disabled = False
        try:
            super()._clean_fields()
        finally:
            for field in disabled:
                field.disabled = True

    def clean(self):
        data = {}
        # Only include data from enabled fields.
        for name, field in self.fields.items():
            if field.disabled:
                continue
            if name in IMAGE_RO_PROPERTIES:
                continue
            if getattr(field.widget, 'readonly', False):
                continue
            # XXX We probably need to filter out the known image attributes.
            value = self.cleaned_data.get(name)
            if isinstance(field.widget, MetaMultiWidget):
                if not value:
                    # An empty array means that the property should not be
                    # set.  Omitting it makes handle() remove the old value.
                    continue
                value = ' '.join((
                    field.widget.operator,
                    ','.join(value),
                ))
            elif value is None or value == '':
                # An empty value means that the property should not be set.
                # Omitting it makes handle() remove the old value.
                continue
            data[name] = value
        return data

    def handle(self, request, data):
        image_id = data.pop('image_id')
        remove_props = []
        for name, value in self.initial.items():
            if name in data:
                continue
            if name == 'image_id' or name in IMAGE_RO_PROPERTIES:
                continue
            field = self.fields.get(name)
            if field is not None and getattr(
                    field.widget, 'readonly', False):
                continue
            remove_props.append(name)
        api.glance.image_update_properties(
            request, image_id, remove_props, **data)
        messages.success(request, _('Metadata was successfully updated.'))
        return True
