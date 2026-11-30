# Copyright 2012 United States Government as represented by the
# Administrator of the National Aeronautics and Space Administration.
# All Rights Reserved.
#
# Copyright 2012 OpenStack Foundation
# Copyright 2012 Nebula, Inc.
# Copyright (c) 2012 X.commerce, a business unit of eBay Inc.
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

import collections
import logging
from operator import attrgetter

from django.utils.translation import gettext_lazy as _

from novaclient import crypto as nova_crypto
from novaclient import exceptions as nova_exceptions
from novaclient.v2 import instance_action as nova_instance_action
from openstack.compute.v2 import server as sdk_server
from openstack import utils as sdk_utils

from horizon import exceptions as horizon_exceptions
from horizon.utils import memoized

from openstack_dashboard.api import _nova
from openstack_dashboard.api import base
from openstack_dashboard.api import cinder
from openstack_dashboard.contrib.developer.profiler import api as profiler
from openstack_dashboard.utils import settings as utils

LOG = logging.getLogger(__name__)

# API static values
INSTANCE_ACTIVE_STATE = 'ACTIVE'
VOLUME_STATE_AVAILABLE = "available"
DEFAULT_QUOTA_NAME = 'default'

# The names the compute API gives its absolute limits. openstacksdk reads them
# under names of its own, maxTotalInstances becomes instances, and offers a
# snake_case alias for each on top of that. Horizon hands the limits to
# usage.quotas and, through the REST API, to the launch instance workflow, and
# both of those know them by the names below.
ABSOLUTE_LIMIT_NAMES = frozenset([
    'maxImageMeta',
    'maxPersonality',
    'maxPersonalitySize',
    'maxSecurityGroupRules',
    'maxSecurityGroups',
    'maxServerGroupMembers',
    'maxServerGroups',
    'maxServerMeta',
    'maxTotalCores',
    'maxTotalFloatingIps',
    'maxTotalInstances',
    'maxTotalKeypairs',
    'maxTotalRAMSize',
    'totalCoresUsed',
    'totalFloatingIpsUsed',
    'totalInstancesUsed',
    'totalRAMUsed',
    'totalSecurityGroupsUsed',
    'totalServerGroupsUsed',
])

get_microversion = _nova.get_microversion
server_get = _nova.server_get
Server = _nova.Server


def is_feature_available(request, features):
    return bool(get_microversion(request, features))


class VolumeMultiattachNotSupported(horizon_exceptions.HorizonException):
    status_code = 400


class VNCConsole(base.APIDictWrapper):
    """Wrapper for a VNC remote console.

    Returned by the compute API as a remote_console object.
    """
    _attrs = ['url', 'type']


class SPICEConsole(base.APIDictWrapper):
    """Wrapper for a SPICE remote console.

    Returned by the compute API as a remote_console object.
    """
    _attrs = ['url', 'type']


class RDPConsole(base.APIDictWrapper):
    """Wrapper for a RDP remote console.

    Returned by the compute API as a remote_console object.
    """
    _attrs = ['url', 'type']


class SerialConsole(base.APIDictWrapper):
    """Wrapper for a serial remote console.

    Returned by the compute API as a remote_console object.
    """
    _attrs = ['url', 'type']


class MKSConsole(base.APIDictWrapper):
    """Wrapper for a MKS remote console.

    Returned by the compute API as a remote_console object.
    """
    _attrs = ['url', 'type']


class Hypervisor(base.APIDictWrapper):
    """Simple wrapper around novaclient.hypervisors.Hypervisor."""

    _attrs = ['manager', '_loaded', '_info', 'hypervisor_hostname', 'id',
              'servers']

    @property
    def servers(self):
        # if hypervisor doesn't have servers, the attribute is not present
        servers = []
        try:
            servers = self._apidict.servers
        except Exception:
            pass

        return servers


class NovaUsage(base.APIResourceWrapper):
    """Simple wrapper around openstack.compute.v2.usage.Usage."""

    _attrs = ['start', 'server_usages', 'stop', 'project_id',
              'total_local_gb_usage', 'total_memory_mb_usage',
              'total_vcpus_usage', 'total_hours']

    def get_summary(self):
        return {'instances': self.total_active_instances,
                'memory_mb': self.memory_mb,
                'vcpus': self.vcpus,
                'vcpu_hours': self.vcpu_hours,
                'local_gb': self.local_gb,
                'disk_gb_hours': self.disk_gb_hours,
                'memory_mb_hours': self.memory_mb_hours}

    @property
    def _active_server_usages(self):
        # A project that ran no instances in the period gets an empty usage
        # back, which the SDK hands over with every field left at None.
        return [s for s in self.server_usages or [] if s['ended_at'] is None]

    @property
    def total_active_instances(self):
        return len(self._active_server_usages)

    @property
    def vcpus(self):
        return sum(s['vcpus'] for s in self._active_server_usages)

    @property
    def vcpu_hours(self):
        return self.total_vcpus_usage or 0

    @property
    def local_gb(self):
        return sum(s['local_gb'] for s in self._active_server_usages)

    @property
    def memory_mb(self):
        return sum(s['memory_mb'] for s in self._active_server_usages)

    @property
    def disk_gb_hours(self):
        return self.total_local_gb_usage or 0

    @property
    def memory_mb_hours(self):
        return self.total_memory_mb_usage or 0


class FlavorExtraSpec(object):
    def __init__(self, flavor_id, key, val):
        self.flavor_id = flavor_id
        self.id = key
        self.key = key
        self.value = val


def _flavor_identifier(flavor):
    return getattr(flavor, 'id', flavor)


def _flavor_extra_specs(request, flavor):
    """Return extra specs for a flavor resource."""
    extras = getattr(flavor, 'extra_specs', None) or {}
    if not extras:
        flavor = _nova.computeclient(request).fetch_flavor_extra_specs(
            _flavor_identifier(flavor))
        extras = flavor.extra_specs or {}
    return dict(extras)


def flavor_to_dict(flavor, computed=False):
    """Serialize a flavor for Horizon UI and REST responses.

    openstacksdk uses pythonic attribute names in ``to_dict()``, but Horizon's
    Angular and legacy JS still expect novaclient-style Nova API key names.
    """
    result = flavor.to_dict(computed=computed)
    if 'ephemeral' in result and 'OS-FLV-EXT-DATA:ephemeral' not in result:
        result['OS-FLV-EXT-DATA:ephemeral'] = result['ephemeral']
    if 'is_public' in result and 'os-flavor-access:is_public' not in result:
        result['os-flavor-access:is_public'] = result['is_public']
    if ('is_disabled' in result and
            'OS-FLV-DISABLED:disabled' not in result):
        result['OS-FLV-DISABLED:disabled'] = result['is_disabled']
    # Bug: nova API stores and returns empty string when swap equals 0
    # https://bugs.launchpad.net/nova/+bug/1408954
    if 'swap' in result and result['swap'] == '':
        result['swap'] = 0
    return result


def server_group_to_dict(server_group):
    """Serialize a server group for Horizon's REST responses.

    openstacksdk reads the members list under member_ids and attaches a
    computed location to every resource. original_names asks for the names
    the compute API itself uses, which is what the server groups panel reads,
    and ignore_none keeps the response to the fields nova answered with.
    """
    return server_group.to_dict(original_names=True, computed=False,
                                ignore_none=True)


def volume_attachment_to_dict(attachment):
    """Serialize a volume attachment for Horizon's REST responses.

    original_names asks for the names the compute API uses, volumeId rather
    than volume_id, and ignore_none keeps the response to the fields nova
    answered with. openstacksdk takes the server id from the request path
    instead of from the response body, so it is not one of the fields
    to_dict returns even though the compute API reports it.
    """
    result = attachment.to_dict(original_names=True, computed=False,
                                ignore_none=True)
    if attachment.server_id:
        result['serverId'] = attachment.server_id
    return result


class QuotaSet(base.QuotaSet):

    # We don't support nova-network, so we exclude nova-network related
    # quota fields from the response.
    ignore_quotas = {
        "floating_ips",
        "fixed_ips",
        "security_groups",
        "security_group_rules",
    }


# Nova took the per-type console actions, os-getVNCConsole and its kin, out
# of the API in microversion 2.6 and put the remote-consoles API in their
# place. novaclient kept asking for the old ones because Horizon talks to it
# at 2.0, where they still answer, while openstacksdk negotiates the
# server's maximum microversion, where they do not. The MKS console already
# went through the new API, so the rest follow it here. openstacksdk derives
# the protocol from the console type, so only the type has to be named.
def _remote_console(request, instance_id, console_type, microversion=None):
    return _nova.computeclient(request, microversion).\
        create_server_remote_console(instance_id, type=console_type)


@profiler.trace
def server_vnc_console(request, instance_id, console_type='novnc'):
    return VNCConsole(_remote_console(request, instance_id, console_type))


@profiler.trace
def server_spice_console(request, instance_id, console_type='spice-html5'):
    return SPICEConsole(_remote_console(request, instance_id, console_type))


@profiler.trace
def server_rdp_console(request, instance_id, console_type='rdp-html5'):
    return RDPConsole(_remote_console(request, instance_id, console_type))


@profiler.trace
def server_serial_console(request, instance_id, console_type='serial'):
    return SerialConsole(_remote_console(request, instance_id, console_type))


@profiler.trace
def server_mks_console(request, instance_id):
    # The compute API only grew the MKS console in microversion 2.8, so keep
    # asking for a version that has it rather than let the SDK find out the
    # hard way on an older cloud.
    microversion = get_microversion(request, "remote_console_mks")
    return MKSConsole(_remote_console(request, instance_id, 'webmks',
                                      microversion))


@profiler.trace
def flavor_create(request, name, memory, vcpu, disk, flavorid='auto',
                  ephemeral=0, swap=0, metadata=None, is_public=True):
    attrs = {
        'name': name,
        'ram': memory,
        'vcpus': vcpu,
        'disk': disk,
        'ephemeral': ephemeral,
        'swap': swap,
        'is_public': is_public,
    }
    if flavorid != 'auto':
        attrs['id'] = flavorid
    flavor = _nova.computeclient(request).create_flavor(**attrs)
    if metadata:
        flavor_extra_set(request, flavor.id, metadata)
    return flavor


@profiler.trace
def flavor_delete(request, flavor_id):
    _nova.computeclient(request).delete_flavor(flavor_id)


@profiler.trace
def flavor_get(request, flavor_id, get_extras=False):
    return _nova.computeclient(request).get_flavor(
        flavor_id, get_extra_specs=get_extras)


@profiler.trace
@memoized.memoized
def flavor_list(request, is_public=None, get_extras=False):
    """Get the list of available instance sizes (flavors)."""
    return list(_nova.computeclient(request).flavors(
        is_public=is_public, get_extra_specs=get_extras))


@profiler.trace
def update_pagination(entities, page_size, marker, reversed_order=False):
    has_more_data = has_prev_data = False
    if len(entities) > page_size:
        has_more_data = True
        entities.pop()
        if marker is not None:
            has_prev_data = True
    # first page condition when reached via prev back
    elif reversed_order and marker is not None:
        has_more_data = True
    # last page condition
    elif marker is not None:
        has_prev_data = True

    # restore the original ordering here
    if reversed_order:
        entities.reverse()

    return entities, has_more_data, has_prev_data


@profiler.trace
@memoized.memoized
def flavor_list_paged(request, is_public=None, min_disk=None, min_ram=None,
                      get_extras=False, marker=None, paginate=False,
                      sort_key="name", sort_dir="desc", reversed_order=False):
    """Get the list of available instance sizes (flavors)."""
    has_more_data = False
    has_prev_data = False

    query = {'is_public': is_public, 'get_extra_specs': get_extras}
    if min_disk is not None:
        query['min_disk'] = min_disk
    if min_ram is not None:
        query['min_ram'] = min_ram

    if paginate:
        if reversed_order:
            sort_dir = 'desc' if sort_dir == 'asc' else 'asc'
        page_size = utils.get_page_size(request)
        query.update({
            'marker': marker,
            'limit': page_size + 1,
            'sort_key': sort_key,
            'sort_dir': sort_dir,
        })
        flavors = list(_nova.computeclient(request).flavors(**query))
        flavors, has_more_data, has_prev_data = update_pagination(
            flavors, page_size, marker, reversed_order)
    else:
        flavors = list(_nova.computeclient(request).flavors(**query))

    return flavors, has_more_data, has_prev_data


@profiler.trace
@memoized.memoized
def flavor_access_list(request, flavor=None):
    """Get the list of access instance sizes (flavors)."""
    if flavor is None:
        return []
    flavor_id = _flavor_identifier(flavor)
    return _nova.computeclient(request).get_flavor_access(flavor_id)


@profiler.trace
def add_tenant_to_flavor(request, flavor, tenant):
    """Add a tenant to the given flavor access list."""
    compute = _nova.computeclient(request)
    flavor_id = _flavor_identifier(flavor)
    tenant_id = _flavor_identifier(tenant)
    compute.flavor_add_tenant_access(flavor_id, tenant_id)
    return flavor_access_list(request, flavor_id)


@profiler.trace
def remove_tenant_from_flavor(request, flavor, tenant):
    """Remove a tenant from the given flavor access list."""
    compute = _nova.computeclient(request)
    flavor_id = _flavor_identifier(flavor)
    tenant_id = _flavor_identifier(tenant)
    compute.flavor_remove_tenant_access(flavor_id, tenant_id)
    return []


@profiler.trace
def flavor_get_extras(request, flavor_id, raw=False, flavor=None):
    """Get flavor extra specs."""
    if flavor is None:
        flavor = flavor_get(request, flavor_id, get_extras=True)
    extras = _flavor_extra_specs(request, flavor)
    if raw:
        return extras
    return [FlavorExtraSpec(flavor_id, key, value) for
            key, value in extras.items()]


@profiler.trace
def flavor_extra_delete(request, flavor_id, keys):
    """Unset the flavor extra spec keys."""
    compute = _nova.computeclient(request)
    for key in keys:
        compute.delete_flavor_extra_specs_property(flavor_id, key)


@profiler.trace
def flavor_extra_set(request, flavor_id, metadata):
    """Set the flavor extra spec keys."""
    if not metadata:
        return None
    return _nova.computeclient(request).create_flavor_extra_specs(
        flavor_id, metadata)


@profiler.trace
def snapshot_create(request, instance_id, name):
    # create_server_image looks the new image up in glance so that it can
    # return it as a resource, while Horizon and its REST API only ever want
    # the id the compute API answers with, so skip the extra lookup.
    computeclient = _nova.computeclient(request)
    return sdk_server.Server(id=instance_id).create_image(computeclient, name)


@profiler.trace
def keypair_create(request, name, key_type='ssh'):
    microversion = get_microversion(request, 'key_types')
    return _nova.computeclient(request, microversion).create_keypair(
        name=name, type=key_type)


@profiler.trace
def keypair_import(request, name, public_key, key_type='ssh'):
    microversion = get_microversion(request, 'key_types')
    return _nova.computeclient(request, microversion).create_keypair(
        name=name, public_key=public_key, type=key_type)


@profiler.trace
def keypair_delete(request, name):
    _nova.computeclient(request).delete_keypair(name)


@profiler.trace
def keypair_list(request):
    microversion = get_microversion(request, 'key_type_list')
    return list(_nova.computeclient(request, microversion).keypairs())


@profiler.trace
def keypair_get(request, name):
    return _nova.computeclient(request).get_keypair(name)


@profiler.trace
def server_create(request, name, image, flavor, key_name, user_data,
                  security_groups, block_device_mapping=None,
                  block_device_mapping_v2=None, nics=None,
                  availability_zone=None, instance_count=1, admin_pass=None,
                  disk_config=None, config_drive=None, meta=None,
                  scheduler_hints=None, description=None):
    microversion = get_microversion(request, ("multiattach",
                                              "bdm2_volume_type",
                                              "instance_description",
                                              "auto_allocated_network"))
    nova_client = _nova.novaclient(request, version=microversion)

    # NOTE(amotoki): Handling auto allocated network
    # Nova API 2.37 or later, it accepts a special string 'auto' for nics
    # which means nova uses a network that is available for a current project
    # if one exists and otherwise it creates a network automatically.
    # This special handling is processed here as JS side assumes 'nics'
    # is a list and it is easiest to handle it here.
    if nics:
        is_auto_allocate = any(nic.get('net-id') == '__auto_allocate__'
                               for nic in nics)
        if is_auto_allocate:
            nics = 'auto'

    kwargs = {}
    if description is not None:
        kwargs['description'] = description

    return Server(nova_client.servers.create(
        name.strip(), image, flavor, userdata=user_data,
        security_groups=security_groups,
        key_name=key_name, block_device_mapping=block_device_mapping,
        block_device_mapping_v2=block_device_mapping_v2,
        nics=nics, availability_zone=availability_zone,
        min_count=instance_count, admin_pass=admin_pass,
        disk_config=disk_config, config_drive=config_drive,
        meta=meta, scheduler_hints=scheduler_hints, **kwargs), request)


@profiler.trace
def server_delete(request, instance_id):
    # novaclient raised a NotFound for a server that is already gone and the
    # delete action reports that back to the user, so keep doing so rather
    # than take the SDK default of staying quiet.
    _nova.computeclient(request).delete_server(instance_id,
                                               ignore_missing=False)
    # Session is available and consistent for the current view
    # among Horizon django servers even in load-balancing setup,
    # so only the view listing the servers will recognize it as
    # own DeleteInstance action performed. Note that dict is passed
    # by reference in python. Quote from django's developer manual:
    # " You can read it and write to request.session at any point
    #   in your view. You can edit it multiple times."
    request.session['server_deleted'] = instance_id


def get_novaclient_with_locked_status(request):
    microversion = get_microversion(request, "locked_attribute")
    return _nova.novaclient(request, version=microversion)


@profiler.trace
def server_list_paged(request,
                      search_opts=None,
                      detailed=True,
                      sort_dir="desc"):
    has_more_data = False
    has_prev_data = False
    nova_client = get_novaclient_with_locked_status(request)
    page_size = utils.get_page_size(request)
    search_opts = {} if search_opts is None else search_opts
    marker = search_opts.get('marker', None)

    if not search_opts.get('all_tenants', False):
        search_opts['project_id'] = request.user.tenant_id

    if search_opts.pop('paginate', False):
        reversed_order = sort_dir == "asc"
        LOG.debug("Notify received on deleted server: %r",
                  ('server_deleted' in request.session))
        deleted = request.session.pop('server_deleted',
                                      None)
        view_marker = 'possibly_deleted' if deleted and marker else 'ok'
        search_opts['marker'] = marker if marker or deleted else None
        search_opts['limit'] = page_size + 1
        # NOTE(amotoki): It looks like the 'sort_keys' must be unique to make
        # the pagination in the nova API works as expected. Multiple servers
        # can have a same 'created_at' as its resolution is a second.
        # To ensure the uniqueness we add 'uuid' to the sort keys.
        # 'display_name' is added before 'uuid' to list servers in the
        # alphabetical order.
        sort_keys = ['created_at', 'display_name', 'uuid']

        servers = [Server(s, request)
                   for s in nova_client.servers.list(detailed, search_opts,
                                                     sort_keys=sort_keys,
                                                     sort_dirs=[sort_dir] * 3)]

        if view_marker == 'possibly_deleted':
            if not servers:
                view_marker = 'head_deleted'
                reversed_order = False
                servers = [Server(s, request)
                           for s in
                           nova_client.servers.list(detailed,
                                                    search_opts=search_opts,
                                                    sort_keys=sort_keys,
                                                    sort_dirs=['desc'] * 3)]
            if not servers:
                view_marker = 'tail_deleted'
                reversed_order = True
                servers = [Server(s, request)
                           for s in
                           nova_client.servers.list(detailed,
                                                    search_opts=search_opts,
                                                    sort_keys=sort_keys,
                                                    sort_dirs=['asc'] * 3)]
        (servers, has_more_data, has_prev_data) = update_pagination(
            servers, page_size, marker, reversed_order)
        has_prev_data = (False
                         if view_marker == 'head_deleted'
                         else has_prev_data)
        has_more_data = (False
                         if view_marker == 'tail_deleted'
                         else has_more_data)
    else:
        servers = [Server(s, request)
                   for s in nova_client.servers.list(detailed, search_opts)]
    return (servers, has_more_data, has_prev_data)


@profiler.trace
def server_list(request, search_opts=None, detailed=True):
    (servers, has_more_data, _) = server_list_paged(request,
                                                    search_opts,
                                                    detailed)
    return (servers, has_more_data)


@profiler.trace
def server_console_output(request, instance_id, tail_length=None):
    """Gets console output of an instance."""
    # The SDK hands back the whole action response where novaclient returned
    # the log on its own, and the console views and the REST API read text.
    console = _nova.computeclient(request).get_server_console_output(
        instance_id, length=tail_length)
    return console.get('output', '')


@profiler.trace
def server_pause(request, instance_id):
    _nova.computeclient(request).pause_server(instance_id)


@profiler.trace
def server_unpause(request, instance_id):
    _nova.computeclient(request).unpause_server(instance_id)


@profiler.trace
def server_suspend(request, instance_id):
    _nova.computeclient(request).suspend_server(instance_id)


@profiler.trace
def server_resume(request, instance_id):
    _nova.computeclient(request).resume_server(instance_id)


@profiler.trace
def server_shelve(request, instance_id):
    _nova.computeclient(request).shelve_server(instance_id)


@profiler.trace
def server_unshelve(request, instance_id):
    _nova.computeclient(request).unshelve_server(instance_id)


@profiler.trace
def server_reboot(request, instance_id, soft_reboot=False):
    reboot_type = 'SOFT' if soft_reboot else 'HARD'
    _nova.computeclient(request).reboot_server(instance_id, reboot_type)


@profiler.trace
def server_rebuild(request, instance_id, image_id, password=None,
                   disk_config=None, description=None):
    kwargs = {}
    if description:
        kwargs['description'] = description
    nc = _nova.get_novaclient_with_instance_desc(request)
    return nc.servers.rebuild(instance_id, image_id, password, disk_config,
                              **kwargs)


@profiler.trace
def server_change_password(request, instance_id, password=None):
    _nova.computeclient(request).change_server_password(instance_id, password)


@profiler.trace
def server_update(request, instance_id, name, description=None):
    nc = _nova.get_novaclient_with_instance_desc(request)
    return nc.servers.update(instance_id, name=name.strip(),
                             description=description)


@profiler.trace
def server_migrate(request, instance_id):
    _nova.computeclient(request).migrate_server(instance_id)


@profiler.trace
def server_live_migrate(request, instance_id, host, block_migration=False,
                        disk_over_commit=False):
    microversion = get_microversion(request, "live_migrate")
    # The SDK drops disk_over_commit by itself from microversion 2.25 on,
    # where the compute API stopped taking it.
    _nova.computeclient(request, microversion).live_migrate_server(
        instance_id, host=host,
        block_migration=block_migration,
        disk_over_commit=disk_over_commit)


# TODO(sdk-nova): openstacksdk builds the resize action body out of the
# flavor alone, with nowhere to put OS-DCF:diskConfig, and the resize
# workflow offers that as the Disk Partition choice. Keep novaclient here
# until the SDK can send it.
@profiler.trace
def server_resize(request, instance_id, flavor, disk_config=None, **kwargs):
    _nova.novaclient(request).servers.resize(instance_id, flavor,
                                             disk_config, **kwargs)


@profiler.trace
def server_confirm_resize(request, instance_id):
    _nova.computeclient(request).confirm_server_resize(instance_id)


@profiler.trace
def server_revert_resize(request, instance_id):
    _nova.computeclient(request).revert_server_resize(instance_id)


@profiler.trace
def server_start(request, instance_id):
    _nova.computeclient(request).start_server(instance_id)


@profiler.trace
def server_stop(request, instance_id):
    _nova.computeclient(request).stop_server(instance_id)


@profiler.trace
def server_lock(request, instance_id):
    microversion = get_microversion(request, "locked_attribute")
    _nova.computeclient(request, microversion).lock_server(instance_id)


@profiler.trace
def server_unlock(request, instance_id):
    microversion = get_microversion(request, "locked_attribute")
    _nova.computeclient(request, microversion).unlock_server(instance_id)


@profiler.trace
def server_metadata_update(request, instance_id, metadata):
    _nova.computeclient(request).set_server_metadata(instance_id, **metadata)


@profiler.trace
def server_metadata_delete(request, instance_id, keys):
    _nova.computeclient(request).delete_server_metadata(instance_id, keys)


@profiler.trace
def server_rescue(request, instance_id, password=None, image=None):
    microversion = get_microversion(request, "rescue_instance_volume_based")
    _nova.computeclient(request, microversion).rescue_server(
        instance_id, admin_pass=password, image=image)


@profiler.trace
def server_unrescue(request, instance_id):
    _nova.computeclient(request).unrescue_server(instance_id)


@profiler.trace
def tenant_quota_get(request, tenant_id):
    return QuotaSet(_nova.novaclient(request).quotas.get(tenant_id))


@profiler.trace
def tenant_quota_update(request, tenant_id, **kwargs):
    if kwargs:
        _nova.novaclient(request).quotas.update(tenant_id, **kwargs)


@profiler.trace
def default_quota_get(request, tenant_id):
    return QuotaSet(_nova.novaclient(request).quotas.defaults(tenant_id))


@profiler.trace
def default_quota_update(request, **kwargs):
    _nova.novaclient(request).quota_classes.update(DEFAULT_QUOTA_NAME,
                                                   **kwargs)


# Nova started splitting the os-simple-tenant-usage responses across several
# pages in microversion 2.40; older clouds answer with the whole usage at once
# and ignore the marker, so asking them for a second page would loop forever.
USAGE_PAGINATION_MICROVERSION = '2.40'


def _get_usage_marker(usage):
    marker = None
    if usage.server_usages:
        marker = usage.server_usages[-1].instance_id
    return marker


def _merge_usage(usage, next_usage):
    # The SDK rebuilds the server usages on every attribute access, so the
    # merged list has to be assigned back instead of extended in place.
    usage.server_usages = usage.server_usages + next_usage.server_usages
    usage.total_hours += next_usage.total_hours
    usage.total_memory_mb_usage += next_usage.total_memory_mb_usage
    usage.total_vcpus_usage += next_usage.total_vcpus_usage
    usage.total_local_gb_usage += next_usage.total_local_gb_usage


def _merge_usage_list(usages, next_usage_list):
    for next_usage in next_usage_list:
        if next_usage.project_id in usages:
            _merge_usage(usages[next_usage.project_id], next_usage)
        else:
            usages[next_usage.project_id] = next_usage


@profiler.trace
def usage_get(request, tenant_id, start, end):
    computeclient = _nova.computeclient(request)
    usage = computeclient.get_usage(tenant_id, start, end)
    if sdk_utils.supports_microversion(computeclient,
                                       USAGE_PAGINATION_MICROVERSION):
        # If the number of instances used to calculate the usage is greater
        # than max_limit, the usage will be split across multiple requests
        # and the responses will need to be merged back together.
        marker = _get_usage_marker(usage)
        while marker:
            next_usage = computeclient.get_usage(tenant_id, start, end,
                                                 marker=marker)
            marker = _get_usage_marker(next_usage)
            if marker:
                _merge_usage(usage, next_usage)
    return NovaUsage(usage)


@profiler.trace
def usage_list(request, start, end):
    computeclient = _nova.computeclient(request)
    # The SDK follows the pagination links on its own, so a project can come
    # back in more than one chunk and those need merging back together.
    usages = collections.OrderedDict()
    _merge_usage_list(usages, computeclient.usages(start, end, detailed=1))
    return [NovaUsage(u) for u in usages.values()]


@profiler.trace
def get_password(request, instance_id, private_key=None):
    password = _nova.computeclient(request).get_server_password(instance_id)
    if private_key and password:
        # The SDK only reads the ciphered password, so keep using the helper
        # novaclient decrypted it with. Horizon itself decrypts in the
        # browser and never passes a key, but the argument is public.
        try:
            password = nova_crypto.decrypt_password(private_key, password)
        except Exception as exc:
            password = '%sFailed to decrypt:\n%s' % (exc, password)
    return password


@profiler.trace
def instance_volume_attach(request, volume_id, instance_id, device):
    # If we have a multiattach volume, we need to use microversion>=2.60.
    volume = cinder.volume_get(request, volume_id)
    if volume.multiattach:
        version = get_microversion(request, 'multiattach')
        if version:
            computeclient = _nova.computeclient(request, version)
        else:
            raise VolumeMultiattachNotSupported(
                _('Multiattach volumes are not yet supported.'))
    else:
        computeclient = _nova.computeclient(request)
    # Nova picks a device name of its own when it is not given one, so leave
    # the key out of the request rather than send a null device.
    attrs = {'device': device} if device else {}
    return computeclient.create_volume_attachment(instance_id, volume_id,
                                                  **attrs)


@profiler.trace
def instance_volume_detach(request, instance_id, att_id):
    # The compute API addresses an attachment by the id of the volume it
    # attaches, which is also what it reports as the attachment id. Hand the
    # instance over as a resource rather than as an id, otherwise the SDK
    # fetches the server to work out which of the two ids is which.
    _nova.computeclient(request).delete_volume_attachment(
        sdk_server.Server(id=instance_id), att_id, ignore_missing=False)


@profiler.trace
def instance_volumes_list(request, instance_id):
    volumes = list(
        _nova.computeclient(request).volume_attachments(instance_id))

    for volume in volumes:
        volume_data = cinder.cinderclient(request).volumes.get(volume.id)
        volume.name = cinder.Volume(volume_data).name

    return volumes


# Nova stopped reporting the hypervisor usage fields (memory, local disk,
# vcpus and running_vms) in microversion 2.88, and openstacksdk asks for the
# highest microversion it knows about unless it is told otherwise. Cap the
# microversion of the hypervisor queries so that the hypervisors table and the
# summary keep showing usage, as they did with novaclient.
HYPERVISOR_USAGE_MICROVERSION = '2.87'


def _hypervisor_microversion(computeclient):
    """Return the highest microversion still reporting hypervisor usage."""
    # Fall back to the capped value when the endpoint does not advertise a
    # microversion range, otherwise the SDK would pick 2.88 again.
    return sdk_utils.maximum_supported_microversion(
        computeclient, HYPERVISOR_USAGE_MICROVERSION
    ) or HYPERVISOR_USAGE_MICROVERSION


@profiler.trace
@memoized.memoized
def hypervisor_list(request):
    # The admin hypervisors panel asks for the list twice per page load, once
    # for the table and once for the usage summary, so memoize it to keep a
    # page load down to a single listing.
    computeclient = _nova.computeclient(request)
    return list(computeclient.hypervisors(
        details=True,
        microversion=_hypervisor_microversion(computeclient)))


@profiler.trace
def hypervisor_stats(request):
    # The os-hypervisors/statistics API was deprecated in nova microversion
    # 2.88 and is not exposed by openstacksdk, so aggregate the summary from
    # the detailed hypervisor list instead.
    stats = {
        'count': 0,
        'vcpus': 0,
        'vcpus_used': 0,
        'memory_size': 0,
        'memory_used': 0,
        'local_disk_size': 0,
        'local_disk_used': 0,
        'running_vms': 0,
    }
    for hypervisor in hypervisor_list(request):
        stats['count'] += 1
        stats['vcpus'] += hypervisor.vcpus or 0
        stats['vcpus_used'] += hypervisor.vcpus_used or 0
        stats['memory_size'] += hypervisor.memory_size or 0
        stats['memory_used'] += hypervisor.memory_used or 0
        stats['local_disk_size'] += hypervisor.local_disk_size or 0
        stats['local_disk_used'] += hypervisor.local_disk_used or 0
        stats['running_vms'] += hypervisor.running_vms or 0
    return stats


@profiler.trace
def hypervisor_search(request, query, servers=True):
    computeclient = _nova.computeclient(request)
    return list(computeclient.hypervisors(
        details=True,
        hypervisor_hostname_pattern=query,
        with_servers=servers,
        microversion=_hypervisor_microversion(computeclient)))


@profiler.trace
def evacuate_host(request, host, target=None, on_shared_storage=False):
    # TODO(jmolle) This should be change for nova atomic api host_evacuate
    hypervisors = _nova.novaclient(request).hypervisors.search(host, True)
    response = []
    err_code = None
    for hypervisor in hypervisors:
        hyper = Hypervisor(hypervisor)
        # if hypervisor doesn't have servers, the attribute is not present
        for server in hyper.servers:
            try:
                _nova.novaclient(request).servers.evacuate(server['uuid'],
                                                           target,
                                                           on_shared_storage)
            except nova_exceptions.ClientException as err:
                err_code = err.code
                msg = _("Name: %(name)s ID: %(uuid)s")
                msg = msg % {'name': server['name'], 'uuid': server['uuid']}
                response.append(msg)

    if err_code:
        msg = _('Failed to evacuate instances: %s') % ', '.join(response)
        raise nova_exceptions.ClientException(err_code, msg)

    return True


@profiler.trace
def migrate_host(request, host, live_migrate=False, disk_over_commit=False,
                 block_migration=False):
    nc = _nova.novaclient(request)
    hypervisors = nc.hypervisors.search(host, True)
    response = []
    err_code = None
    for hyper in hypervisors:
        for server in getattr(hyper, "servers", []):
            try:
                if live_migrate:
                    instance = server_get(request, server['uuid'])

                    # Checking that instance can be live-migrated
                    if instance.status in ["ACTIVE", "PAUSED"]:
                        nc.servers.live_migrate(
                            server['uuid'],
                            None,
                            block_migration,
                            disk_over_commit
                        )
                    else:
                        nc.servers.migrate(server['uuid'])
                else:
                    nc.servers.migrate(server['uuid'])
            except nova_exceptions.ClientException as err:
                err_code = err.code
                msg = _("Name: %(name)s ID: %(uuid)s")
                msg = msg % {'name': server['name'], 'uuid': server['uuid']}
                response.append(msg)

    if err_code:
        msg = _('Failed to migrate instances: %s') % ', '.join(response)
        raise nova_exceptions.ClientException(err_code, msg)

    return True


@profiler.trace
def tenant_absolute_limits(request, reserved=False, tenant_id=None):
    # Nova does not allow to specify tenant_id for non-admin users
    # even if tenant_id matches a tenant_id of the user.
    if tenant_id == request.user.tenant_id:
        tenant_id = None
    query = {}
    if reserved:
        query['reserved'] = 1
    if tenant_id:
        query['tenant_id'] = tenant_id
    limits = _nova.computeclient(request).get_limits(**query).absolute
    # original_names asks for the compute API names rather than the SDK ones,
    # ignore_none leaves out the limits this cloud does not report and
    # computed=False the location the SDK attaches to every resource.
    limits = limits.to_dict(original_names=True, computed=False,
                            ignore_none=True)
    limits_dict = {}
    for name, value in limits.items():
        if name not in ABSOLUTE_LIMIT_NAMES:
            # One of the SDK's own aliases for a limit already collected.
            continue
        if value < 0:
            # Workaround for nova bug 1370867 that absolute_limits
            # returns negative value for total.*Used instead of 0.
            # For such case, replace negative values with 0.
            if name.startswith('total') and name.endswith('Used'):
                limits_dict[name] = 0
            else:
                # -1 is used to represent unlimited quotas
                limits_dict[name] = float("inf")
        else:
            limits_dict[name] = value
    return limits_dict


@profiler.trace
def availability_zone_list(request, detailed=False):
    zones = list(_nova.computeclient(request).availability_zones(
        details=detailed))
    zones.sort(key=attrgetter('name'))
    return zones


# Nova replaced the policies list with a single policy string in microversion
# 2.64 and dropped the metadata field along with it. The server groups panel
# reads both, so Horizon has to stay below that version. The two microversion
# features used here, servergroup_soft_policies and servergroup_user_info,
# already top out at 2.60, but a listing asks for no feature at all and
# openstacksdk would otherwise request 2.64, the newest version it knows.
SERVER_GROUP_POLICIES_MICROVERSION = '2.63'


def _server_group_microversion(computeclient):
    """Return the highest microversion still reporting the policies list."""
    return sdk_utils.maximum_supported_microversion(
        computeclient, SERVER_GROUP_POLICIES_MICROVERSION)


@profiler.trace
def server_group_list(request):
    computeclient = _nova.computeclient(request)
    return list(computeclient.server_groups(
        microversion=_server_group_microversion(computeclient)))


@profiler.trace
def server_group_create(request, **kwargs):
    microversion = get_microversion(request, "servergroup_soft_policies")
    return _nova.computeclient(request, microversion).create_server_group(
        **kwargs)


@profiler.trace
def server_group_delete(request, servergroup_id):
    # novaclient raised a NotFound for a group that is already gone and the
    # delete action reports that back to the user, so keep doing so rather
    # than take the SDK default of staying quiet.
    _nova.computeclient(request).delete_server_group(servergroup_id,
                                                     ignore_missing=False)


@profiler.trace
def server_group_get(request, servergroup_id):
    microversion = get_microversion(request, "servergroup_user_info")
    return _nova.computeclient(request, microversion).get_server_group(
        servergroup_id)


@profiler.trace
def service_list(request, binary=None):
    query = {}
    if binary is not None:
        query['binary'] = binary
    return list(_nova.computeclient(request).services(**query))


@profiler.trace
def service_enable(request, host, binary):
    return _nova.computeclient(request).enable_service(
        None, host=host, binary=binary)


@profiler.trace
def service_disable(request, host, binary, reason=None):
    return _nova.computeclient(request).disable_service(
        None, host=host, binary=binary, disabled_reason=reason)


@profiler.trace
def aggregate_details_list(request):
    result = []
    c = _nova.novaclient(request)
    for aggregate in c.aggregates.list():
        result.append(c.aggregates.get_details(aggregate.id))
    return result


@profiler.trace
def aggregate_create(request, name, availability_zone=None):
    return _nova.novaclient(request).aggregates.create(name, availability_zone)


@profiler.trace
def aggregate_delete(request, aggregate_id):
    return _nova.novaclient(request).aggregates.delete(aggregate_id)


@profiler.trace
def aggregate_get(request, aggregate_id):
    return _nova.novaclient(request).aggregates.get(aggregate_id)


@profiler.trace
def aggregate_update(request, aggregate_id, values):
    _nova.novaclient(request).aggregates.update(aggregate_id, values)


@profiler.trace
def aggregate_set_metadata(request, aggregate_id, metadata):
    return _nova.novaclient(request).aggregates.set_metadata(aggregate_id,
                                                             metadata)


@profiler.trace
def add_host_to_aggregate(request, aggregate_id, host):
    _nova.novaclient(request).aggregates.add_host(aggregate_id, host)


@profiler.trace
def remove_host_from_aggregate(request, aggregate_id, host):
    _nova.novaclient(request).aggregates.remove_host(aggregate_id, host)


@profiler.trace
def interface_attach(request,
                     server, port_id=None, net_id=None, fixed_ip=None):
    # Nova matches the attachment body against a schema that takes no nulls,
    # and the SDK sends every attribute it is handed, so pass on only the
    # ones the caller gave a value for.
    attrs = {}
    if port_id:
        attrs['port_id'] = port_id
    if net_id:
        attrs['net_id'] = net_id
    if fixed_ip:
        # The compute API takes a list of addresses where Horizon offers a
        # single one.
        attrs['fixed_ips'] = [{'ip_address': fixed_ip}]
    return _nova.computeclient(request).create_server_interface(server,
                                                                **attrs)


@profiler.trace
def interface_detach(request, server, port_id):
    # novaclient raised a NotFound for an interface that is already gone and
    # the form reports that back to the user, so keep doing so rather than
    # take the SDK default of staying quiet.
    _nova.computeclient(request).delete_server_interface(
        port_id, server=server, ignore_missing=False)


@profiler.trace
def can_set_server_password():
    return utils.get_dict_config('OPENSTACK_HYPERVISOR_FEATURES',
                                 'can_set_password')


@profiler.trace
def instance_action_list(request, instance_id):
    return nova_instance_action.InstanceActionManager(
        _nova.novaclient(request)).list(instance_id)


@profiler.trace
def can_set_mount_point():
    """Return the Hypervisor's capability of setting mount points."""
    return utils.get_dict_config('OPENSTACK_HYPERVISOR_FEATURES',
                                 'can_set_mount_point')


@profiler.trace
def requires_keypair():
    return utils.get_dict_config('OPENSTACK_HYPERVISOR_FEATURES',
                                 'requires_keypair')


def can_set_quotas():
    return utils.get_dict_config('OPENSTACK_HYPERVISOR_FEATURES',
                                 'enable_quotas')
