# Copyright 2012 United States Government as represented by the
# Administrator of the National Aeronautics and Space Administration.
# All Rights Reserved.
#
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
from unittest import mock

from django.conf import settings
from django import http
from django.test.utils import override_settings

from novaclient import api_versions
from novaclient import exceptions as nova_exceptions
from novaclient.v2 import quotas

import openstack.compute.v2 as compute_v2
from openstack.compute.v2 import availability_zone as az_resource
from openstack.compute.v2 import flavor as flavor_resource
from openstack.compute.v2 import hypervisor as hypervisor_resource
from openstack.compute.v2 import keypair as keypair_resource
from openstack.compute.v2 import limits as limits_resource
from openstack.compute.v2 import server as sdk_server_resource
from openstack.compute.v2 import server_group as server_group_resource
from openstack.compute.v2 import server_interface as server_interface_resource
from openstack.compute.v2 import service as service_resource
from openstack.compute.v2 import usage as usage_resource
from openstack.compute.v2 import volume_attachment as volume_attachment_res
from openstack import resource as sdk_resource
from openstack.test import fakes

from horizon import exceptions as horizon_exceptions
from openstack_dashboard import api
from openstack_dashboard.test import helpers as test


class ServerWrapperTests(test.TestCase):

    def test_get_base_attribute(self):
        server = api.nova.Server(self.servers.first(), self.request)
        self.assertEqual(self.servers.first().id, server.id)

    @mock.patch.object(api.glance, 'image_get')
    def test_image_name(self, mock_image_get):
        image = self.images.first()
        mock_image_get.return_value = image

        server = api.nova.Server(self.servers.first(), self.request)
        self.assertEqual(image.name, server.image_name)
        mock_image_get.assert_called_once_with(test.IsHttpRequest(), image.id)

    @mock.patch.object(api.glance, 'image_get')
    def test_image_name_no_glance_service(self, mock_image_get):
        server = self.servers.first()
        exc_catalog = horizon_exceptions.ServiceCatalogException('image')
        mock_image_get.side_effect = exc_catalog

        server = api.nova.Server(server, self.request)
        self.assertIsNone(server.image_name)
        mock_image_get.assert_called_once_with(test.IsHttpRequest(),
                                               server.image['id'])


class ComputeApiTests(test.APIMockTestCase):

    def _mock_current_version(self, mock_novaclient, version,
                              min_version=None):
        ver = mock.Mock()
        ver.min_version = min_version or '2.1'
        ver.version = version
        mock_novaclient.versions.get_current.return_value = ver

    def _other_request(self):
        request = http.HttpRequest()
        request.user = self.request.user
        return request

    @mock.patch.object(api._nova, 'novaclient')
    def test_get_microversion_caches_version_range(self, mock_novaclient):
        novaclient = mock_novaclient.return_value
        self._mock_current_version(novaclient, '2.60')

        # get_microversion() is memoized per request, so use two requests.
        for request in (self.request, self._other_request()):
            microversion = api.nova.get_microversion(request, 'multiattach')
            self.assertEqual('2.60', microversion.get_string())

        novaclient.versions.get_current.assert_called_once_with()

    @mock.patch.object(api._nova, 'novaclient')
    def test_get_microversion_null_version_not_cached(self, mock_novaclient):
        novaclient = mock_novaclient.return_value
        novaclient.versions.get_current.return_value = None

        for request in (self.request, self._other_request()):
            api.nova.get_microversion(request, 'multiattach')

        self.assertEqual(2, novaclient.versions.get_current.call_count)

    @mock.patch.object(api._nova, 'novaclient')
    def test_server_list(self, mock_novaclient):
        servers = self.servers.list()

        novaclient = mock_novaclient.return_value
        self._mock_current_version(novaclient, '2.40')
        novaclient.servers.list.return_value = servers

        ret_val, has_more = api.nova.server_list(
            self.request,
            search_opts={'all_tenants': True})
        for server in ret_val:
            self.assertIsInstance(server, api.nova.Server)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.servers.list.assert_called_once_with(
            True, {'all_tenants': True})

    @mock.patch.object(api._nova, 'novaclient')
    def test_server_list_pagination(self, mock_novaclient):
        page_size = settings.API_RESULT_PAGE_SIZE
        servers = self.servers.list()
        novaclient = mock_novaclient.return_value
        self._mock_current_version(novaclient, '2.45')
        novaclient.servers.list.return_value = servers

        ret_val, has_more = api.nova.server_list(self.request,
                                                 {'marker': None,
                                                  'paginate': True,
                                                  'all_tenants': True})
        for server in ret_val:
            self.assertIsInstance(server, api.nova.Server)
        self.assertFalse(has_more)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.servers.list.assert_called_once_with(
            True,
            {'all_tenants': True,
             'marker': None,
             'limit': page_size + 1},
            sort_dirs=['desc', 'desc', 'desc'],
            sort_keys=['created_at', 'display_name', 'uuid'])

    @override_settings(API_RESULT_PAGE_SIZE=1)
    @mock.patch.object(api._nova, 'novaclient')
    def test_server_list_pagination_more(self, mock_novaclient):
        page_size = settings.API_RESULT_PAGE_SIZE
        servers = self.servers.list()
        novaclient = mock_novaclient.return_value
        self._mock_current_version(novaclient, '2.45')
        novaclient.servers.list.return_value = servers[:page_size + 1]

        ret_val, has_more = api.nova.server_list(self.request,
                                                 {'marker': None,
                                                  'paginate': True,
                                                  'all_tenants': True})

        for server in ret_val:
            self.assertIsInstance(server, api.nova.Server)
        self.assertEqual(page_size, len(ret_val))
        self.assertTrue(has_more)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.servers.list.assert_called_once_with(
            True,
            {'all_tenants': True,
             'marker': None,
             'limit': page_size + 1},
            sort_dirs=['desc', 'desc', 'desc'],
            sort_keys=['created_at', 'display_name', 'uuid'])

    @mock.patch.object(api._nova, 'novaclient')
    def test_server_get(self, mock_novaclient):
        server = self.servers.first()

        novaclient = mock_novaclient.return_value
        self._mock_current_version(novaclient, '2.45')
        novaclient.servers.get.return_value = server

        ret_val = api.nova.server_get(self.request, server.id)
        self.assertIsInstance(ret_val, api.nova.Server)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.servers.get.assert_called_once_with(server.id)

    @mock.patch.object(api._nova, 'novaclient')
    def test_cold_migrate_host_succeed(self, mock_novaclient):
        hypervisor = self.hypervisors.first()
        novaclient = mock_novaclient.return_value
        novaclient.hypervisors.search.return_value = [hypervisor]
        novaclient.servers.migrate.return_value = None

        ret_val = api.nova.migrate_host(self.request, "host", False, True,
                                        True)

        self.assertTrue(ret_val)
        novaclient.hypervisors.search.assert_called_once_with('host', True)
        novaclient.servers.migrate.assert_called_once_with('test_uuid')

    @mock.patch.object(api._nova, 'novaclient')
    def test_cold_migrate_host_fails(self, mock_novaclient):
        hypervisor = self.hypervisors.first()
        novaclient = mock_novaclient.return_value
        novaclient.hypervisors.search.return_value = [hypervisor]
        novaclient.servers.migrate.side_effect = \
            nova_exceptions.ClientException(404)

        self.assertRaises(nova_exceptions.ClientException,
                          api.nova.migrate_host,
                          self.request, "host", False, True, True)
        novaclient.hypervisors.search.assert_called_once_with('host', True)
        novaclient.servers.migrate.assert_called_once_with('test_uuid')

    @mock.patch.object(api._nova, 'novaclient')
    def test_live_migrate_host_with_active_vm(self, mock_novaclient):
        hypervisor = self.hypervisors.first()
        server = self.servers.first()
        novaclient = mock_novaclient.return_value
        server_uuid = hypervisor.servers[0]["uuid"]

        self._mock_current_version(novaclient, '2.45')
        novaclient.hypervisors.search.return_value = [hypervisor]
        novaclient.servers.get.return_value = server
        novaclient.servers.live_migrate.return_value = None

        ret_val = api.nova.migrate_host(self.request, "host", True, True,
                                        True)

        self.assertTrue(ret_val)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.hypervisors.search.assert_called_once_with('host', True)
        novaclient.servers.get.assert_called_once_with(server_uuid)
        novaclient.servers.live_migrate.assert_called_once_with(
            server_uuid, None, True, True)

    @mock.patch.object(api._nova, 'novaclient')
    def test_live_migrate_host_with_paused_vm(self, mock_novaclient):
        hypervisor = self.hypervisors.first()
        server = self.servers.list()[3]
        novaclient = mock_novaclient.return_value
        server_uuid = hypervisor.servers[0]["uuid"]

        self._mock_current_version(novaclient, '2.45')
        novaclient.hypervisors.search.return_value = [hypervisor]
        novaclient.servers.get.return_value = server
        novaclient.servers.live_migrate.return_value = None

        ret_val = api.nova.migrate_host(self.request, "host", True, True, True)

        self.assertTrue(ret_val)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.hypervisors.search.assert_called_once_with('host', True)
        novaclient.servers.get.assert_called_once_with(server_uuid)
        novaclient.servers.live_migrate.assert_called_once_with(
            server_uuid, None, True, True)

    @mock.patch.object(api._nova, 'novaclient')
    def test_live_migrate_host_without_running_vm(self, mock_novaclient):
        hypervisor = self.hypervisors.first()
        server = self.servers.list()[1]
        novaclient = mock_novaclient.return_value
        server_uuid = hypervisor.servers[0]["uuid"]

        self._mock_current_version(novaclient, '2.45')
        novaclient.hypervisors.search.return_value = [hypervisor]
        novaclient.servers.get.return_value = server
        novaclient.servers.migrate.return_value = None

        ret_val = api.nova.migrate_host(self.request, "host", True, True, True)

        self.assertTrue(ret_val)
        novaclient.versions.get_current.assert_called_once_with()
        novaclient.hypervisors.search.assert_called_once_with('host', True)
        novaclient.servers.get.assert_called_once_with(server_uuid)
        novaclient.servers.migrate.assert_called_once_with(server_uuid)

    @mock.patch.object(api._nova, 'novaclient')
    def test_tenant_quota_get(self, mock_novaclient):
        tenant_id = '10'
        quota_data = {
            'cores': 20,
            'injected_file_content_bytes': 10240,
            'injected_file_path_bytes': 255,
            'injected_files': 5,
            'instances': 10,
            'key_pairs': 100,
            'metadata_items': 128,
            'ram': 51200,
            'server_group_members': 10,
            'server_groups': 10,
            'fixed_ips': -1,
            'floating_ips': 10,
            'security_groups': 10,
            'security_group_rules': 20,
        }
        nova_qs = quotas.QuotaSet(quotas.QuotaSetManager(None), quota_data)

        novaclient = mock_novaclient.return_value
        novaclient.quotas.get.return_value = nova_qs

        ret_val = api.nova.tenant_quota_get(self.request, tenant_id)
        ret_keys = [q.name for q in ret_val]
        ignore_keys = {'fixed_ips', 'floating_ips',
                       'security_groups', 'security_group_rules'}
        expected_keys = set(quota_data.keys()) - ignore_keys
        # Check ignore_keys are not included
        self.assertEqual(expected_keys, set(ret_keys))
        for key in expected_keys:
            self.assertEqual(quota_data[key], ret_val.get(key).limit)
        novaclient.quotas.get.assert_called_once_with(tenant_id)

    @test.create_mocks({api.nova: ['get_microversion'],
                        api._nova: ['novaclient']})
    def _test_server_create(self, extra_kwargs=None, expected_kwargs=None):
        extra_kwargs = extra_kwargs or {}
        expected_kwargs = expected_kwargs or {}
        expected_kwargs.setdefault('nics', None)

        self.mock_get_microversion.return_value = mock.sentinel.microversion
        novaclient = mock.Mock()
        self.mock_novaclient.return_value = novaclient

        ret = api.nova.server_create(
            mock.sentinel.request,
            'vm1', 'image1', 'flavor1', 'key1', 'userdata1', ['sg1'],
            **extra_kwargs)

        self.assertIsInstance(ret, api.nova.Server)
        self.mock_get_microversion.assert_called_once_with(
            mock.sentinel.request, (
                'multiattach',
                'bdm2_volume_type',
                'instance_description',
                'auto_allocated_network',
            )
        )
        self.mock_novaclient.assert_called_once_with(
            mock.sentinel.request, version=mock.sentinel.microversion)
        novaclient.servers.create.assert_called_once_with(
            'vm1', 'image1', 'flavor1', userdata='userdata1',
            security_groups=['sg1'], key_name='key1',
            block_device_mapping=None, block_device_mapping_v2=None,
            availability_zone=None, min_count=1, admin_pass=None,
            disk_config=None, config_drive=None, meta=None,
            scheduler_hints=None, **expected_kwargs)

    def test_server_create(self):
        self._test_server_create()

    def test_server_create_with_description(self):
        kwargs = {'description': 'desc1'}
        self._test_server_create(extra_kwargs=kwargs, expected_kwargs=kwargs)

    def test_server_create_with_normal_nics(self):
        kwargs = {
            'nics': [
                {'net-id': 'net1'},
                {'port-id': 'port1'},
            ]
        }
        self._test_server_create(extra_kwargs=kwargs, expected_kwargs=kwargs)

    def test_server_create_with_auto_nic(self):
        kwargs = {
            'nics': [
                {'net-id': api.neutron.AUTO_ALLOCATE_ID},
            ]
        }
        self._test_server_create(extra_kwargs=kwargs,
                                 expected_kwargs={'nics': 'auto'})

    def test_server_create_with_auto_nic_with_others(self):
        # This actually never happens. Just for checking the logic.
        kwargs = {
            'nics': [
                {'net-id': 'net1'},
                {'net-id': api.neutron.AUTO_ALLOCATE_ID},
                {'port-id': 'port1'},
            ]
        }
        self._test_server_create(extra_kwargs=kwargs,
                                 expected_kwargs={'nics': 'auto'})


class FlavorApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            api._nova, 'computeclient', autospec=compute_v2.Proxy)
        self.mock_computeclient = patcher.start()
        self.computeclient = self.mock_computeclient.return_value
        self.addCleanup(patcher.stop)

    def _sdk_flavor(self, nova_flavor=None, **attrs):
        if nova_flavor is None:
            nova_flavor = self.flavors.first()
        defaults = {
            'id': nova_flavor.id,
            'name': nova_flavor.name,
            'ram': nova_flavor.ram,
            'vcpus': nova_flavor.vcpus,
            'disk': nova_flavor.disk,
            'swap': getattr(nova_flavor, 'swap', 0) or 0,
            'ephemeral': getattr(
                nova_flavor, 'OS-FLV-EXT-DATA:ephemeral', 0) or 0,
            'is_public': nova_flavor.is_public,
        }
        defaults.update(attrs)
        return fakes.generate_fake_resource(
            flavor_resource.Flavor, **defaults)

    def test_flavor_list_no_extras(self):
        flavors = [self._sdk_flavor(f) for f in self.flavors.list()]
        self.computeclient.flavors.return_value = flavors

        api_flavors = api.nova.flavor_list(self.request)

        self.assertEqual(len(flavors), len(api_flavors))
        self.computeclient.flavors.assert_called_once_with(
            is_public=None, get_extra_specs=False)

    def test_flavor_get_no_extras(self):
        flavor = self._sdk_flavor(self.flavors.list()[1])
        self.computeclient.get_flavor.return_value = flavor

        api_flavor = api.nova.flavor_get(self.request, flavor.id)

        self.assertEqual(api_flavor.id, flavor.id)
        self.computeclient.get_flavor.assert_called_once_with(
            flavor.id, get_extra_specs=False)

    def _test_flavor_list_paged(self, reversed_order=False, paginate=True):
        page_size = settings.API_RESULT_PAGE_SIZE
        flavors = [self._sdk_flavor(f) for f in self.flavors.list()]
        order = 'asc' if reversed_order else 'desc'
        self.computeclient.flavors.return_value = flavors

        api_flavors, has_more, has_prev = api.nova.flavor_list_paged(
            self.request, None, None, None, paginate=paginate,
            reversed_order=reversed_order)

        for api_flavor in api_flavors:
            self.assertIsInstance(api_flavor, flavor_resource.Flavor)
        self.assertFalse(has_more)
        self.assertFalse(has_prev)
        if paginate:
            self.computeclient.flavors.assert_called_once_with(
                is_public=None, get_extra_specs=False, marker=None,
                limit=page_size + 1, sort_key='name', sort_dir=order)
        else:
            self.computeclient.flavors.assert_called_once_with(
                is_public=None, get_extra_specs=False)

    @override_settings(API_RESULT_PAGE_SIZE=1)
    def test_flavor_list_pagination_more_and_prev(self):
        page_size = settings.API_RESULT_PAGE_SIZE
        flavors = [self._sdk_flavor(f) for f in self.flavors.list()]
        marker = flavors[0].id
        self.computeclient.flavors.return_value = flavors[1:page_size + 2]

        api_flavors, has_more, has_prev = api.nova.flavor_list_paged(
            self.request,
            None,
            None,
            None,
            False,
            marker,
            paginate=True)

        for api_flavor in api_flavors:
            self.assertIsInstance(api_flavor, flavor_resource.Flavor)
        self.assertEqual(page_size, len(api_flavors))
        self.assertTrue(has_more)
        self.assertTrue(has_prev)
        self.computeclient.flavors.assert_called_once_with(
            is_public=None, get_extra_specs=False, marker=marker,
            limit=page_size + 1, sort_key='name', sort_dir='desc')

    def test_flavor_list_paged_default_order(self):
        self._test_flavor_list_paged()

    def test_flavor_list_paged_reversed_order(self):
        self._test_flavor_list_paged(reversed_order=True)

    def test_flavor_list_paged_paginate_false(self):
        self._test_flavor_list_paged(paginate=False)

    def test_flavor_create(self):
        nova_flavor = self.flavors.first()
        flavor = self._sdk_flavor(nova_flavor)
        self.computeclient.create_flavor.return_value = flavor

        api_flavor = api.nova.flavor_create(self.request,
                                            nova_flavor.name,
                                            nova_flavor.ram,
                                            nova_flavor.vcpus,
                                            nova_flavor.disk)

        self.assertIsInstance(api_flavor, flavor_resource.Flavor)
        self.assertEqual(nova_flavor.name, api_flavor.name)
        self.assertEqual(nova_flavor.ram, api_flavor.ram)
        self.assertEqual(nova_flavor.vcpus, api_flavor.vcpus)
        self.assertEqual(nova_flavor.disk, api_flavor.disk)
        self.assertEqual(0, api_flavor.ephemeral)
        self.assertEqual(0, api_flavor.swap)
        self.assertTrue(api_flavor.is_public)

        self.computeclient.create_flavor.assert_called_once_with(
            name=nova_flavor.name, ram=nova_flavor.ram,
            vcpus=nova_flavor.vcpus, disk=nova_flavor.disk,
            ephemeral=0, swap=0, is_public=True)

    def test_flavor_delete(self):
        flavor = self._sdk_flavor()

        api_val = api.nova.flavor_delete(self.request, flavor.id)

        self.assertIsNone(api_val)
        self.computeclient.delete_flavor.assert_called_once_with(flavor.id)

    def test_flavor_access_list(self):
        flavor_access = self.flavor_access.list()
        nova_flavor = [f for f in self.flavors.list() if f.id ==
                       flavor_access[0].flavor_id][0]
        flavor = self._sdk_flavor(nova_flavor)

        self.computeclient.get_flavor_access.return_value = [
            {'flavor_id': access.flavor_id, 'tenant_id': access.tenant_id}
            for access in flavor_access]

        api_flavor_access = api.nova.flavor_access_list(self.request, flavor.id)

        self.assertEqual(len(flavor_access), len(api_flavor_access))
        for access in api_flavor_access:
            self.assertEqual(access['flavor_id'], flavor.id)
        self.computeclient.get_flavor_access.assert_called_once_with(
            flavor.id)

    def test_add_tenant_to_flavor(self):
        flavor_access = [self.flavor_access.first()]
        nova_flavor = [f for f in self.flavors.list() if f.id ==
                       flavor_access[0].flavor_id][0]
        tenant = [t for t in self.tenants.list() if t.id ==
                  flavor_access[0].tenant_id][0]
        flavor = self._sdk_flavor(nova_flavor)
        self.computeclient.get_flavor_access.return_value = [
            {'flavor_id': access.flavor_id, 'tenant_id': access.tenant_id}
            for access in flavor_access]

        api_flavor_access = api.nova.add_tenant_to_flavor(self.request,
                                                          flavor,
                                                          tenant)
        self.assertIsInstance(api_flavor_access, list)
        self.assertEqual(len(flavor_access), len(api_flavor_access))

        for access in api_flavor_access:
            self.assertEqual(access['flavor_id'], flavor.id)
            self.assertEqual(access['tenant_id'], tenant.id)

        self.computeclient.flavor_add_tenant_access.assert_called_once_with(
            flavor.id, tenant.id)

    def test_remove_tenant_from_flavor(self):
        flavor_access = [self.flavor_access.first()]
        nova_flavor = [f for f in self.flavors.list() if f.id ==
                       flavor_access[0].flavor_id][0]
        tenant = [t for t in self.tenants.list() if t.id ==
                  flavor_access[0].tenant_id][0]
        flavor = self._sdk_flavor(nova_flavor)

        api_val = api.nova.remove_tenant_from_flavor(self.request,
                                                     flavor,
                                                     tenant)

        self.assertEqual(len(api_val), len([]))
        self.assertIsInstance(api_val, list)
        self.computeclient.flavor_remove_tenant_access.assert_called_once_with(
            flavor.id, tenant.id)


class AvailabilityZoneApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

    def _sdk_availability_zone(self, nova_zone=None, **attrs):
        if nova_zone is None:
            nova_zone = self.availability_zones.first()
        defaults = {
            'name': nova_zone.name,
            'state': nova_zone.state,
            'hosts': nova_zone.hosts,
        }
        defaults.update(attrs)
        return fakes.generate_fake_resource(
            az_resource.AvailabilityZone, **defaults)

    def test_availability_zone_list(self):
        zones = [
            self._sdk_availability_zone(name='john'),
            self._sdk_availability_zone(name='sam'),
            self._sdk_availability_zone(name='bob'),
        ]
        self.computeclient.availability_zones.return_value = zones

        ret_val = api.nova.availability_zone_list(self.request, detailed=False)

        self.assertEqual([zone.name for zone in ret_val],
                         ['bob', 'john', 'sam'])
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.availability_zones.assert_called_once_with(
            details=False)

    def test_availability_zone_list_detailed(self):
        zones = [self._sdk_availability_zone()]
        self.computeclient.availability_zones.return_value = zones

        ret_val = api.nova.availability_zone_list(self.request, detailed=True)

        self.assertEqual(len(zones), len(ret_val))
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.availability_zones.assert_called_once_with(
            details=True)


class KeypairApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

    def _sdk_keypair(self, nova_keypair=None, **attrs):
        if nova_keypair is None:
            nova_keypair = self.keypairs.first()
        defaults = {
            'name': nova_keypair.name,
            'type': 'ssh',
        }
        defaults.update(attrs)
        return fakes.generate_fake_resource(
            keypair_resource.Keypair, **defaults)

    @mock.patch.object(api.nova, 'get_microversion')
    def test_keypair_list(self, mock_get_microversion):
        keypairs = [self._sdk_keypair()]
        mock_get_microversion.return_value = mock.sentinel.microversion
        self.computeclient.keypairs.return_value = keypairs

        api_keypairs = api.nova.keypair_list(self.request)

        self.assertEqual(len(keypairs), len(api_keypairs))
        mock_get_microversion.assert_called_once_with(
            self.request, 'key_type_list')
        self.mock_computeclient.assert_called_once_with(
            self.request, mock.sentinel.microversion)
        self.computeclient.keypairs.assert_called_once_with()

    def test_keypair_get(self):
        keypair = self._sdk_keypair()
        self.computeclient.get_keypair.return_value = keypair

        api_keypair = api.nova.keypair_get(self.request, keypair.name)

        self.assertEqual(api_keypair.name, keypair.name)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.get_keypair.assert_called_once_with(keypair.name)

    @mock.patch.object(api.nova, 'get_microversion')
    def test_keypair_create(self, mock_get_microversion):
        keypair = self._sdk_keypair()
        mock_get_microversion.return_value = mock.sentinel.microversion
        self.computeclient.create_keypair.return_value = keypair

        api_keypair = api.nova.keypair_create(self.request, keypair.name,
                                              key_type='ssh')

        self.assertEqual(api_keypair.name, keypair.name)
        mock_get_microversion.assert_called_once_with(
            self.request, 'key_types')
        self.mock_computeclient.assert_called_once_with(
            self.request, mock.sentinel.microversion)
        self.computeclient.create_keypair.assert_called_once_with(
            name=keypair.name, type='ssh')

    @mock.patch.object(api.nova, 'get_microversion')
    def test_keypair_import(self, mock_get_microversion):
        keypair = self._sdk_keypair()
        mock_get_microversion.return_value = mock.sentinel.microversion
        self.computeclient.create_keypair.return_value = keypair

        api_keypair = api.nova.keypair_import(
            self.request, keypair.name, 'public-key', key_type='ssh')

        self.assertEqual(api_keypair.name, keypair.name)
        mock_get_microversion.assert_called_once_with(
            self.request, 'key_types')
        self.mock_computeclient.assert_called_once_with(
            self.request, mock.sentinel.microversion)
        self.computeclient.create_keypair.assert_called_once_with(
            name=keypair.name, public_key='public-key', type='ssh')

    def test_keypair_delete(self):
        keypair = self._sdk_keypair()

        api_val = api.nova.keypair_delete(self.request, keypair.name)

        self.assertIsNone(api_val)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.delete_keypair.assert_called_once_with(keypair.name)


class ServiceApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

    def test_service_list(self):
        services = self.services.list()
        self.computeclient.services.return_value = services

        api_services = api.nova.service_list(self.request)

        self.assertEqual(len(services), len(api_services))
        self.assertIsInstance(api_services[0], service_resource.Service)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.services.assert_called_once_with()

    def test_service_list_with_binary(self):
        services = self.services.list()
        self.computeclient.services.return_value = services

        api_services = api.nova.service_list(
            self.request, binary='nova-compute')

        self.assertEqual(len(services), len(api_services))
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.services.assert_called_once_with(
            binary='nova-compute')

    def test_service_enable(self):
        service = self.services.first()
        self.computeclient.enable_service.return_value = service

        api_service = api.nova.service_enable(
            self.request, 'devstack001', 'nova-compute')

        self.assertEqual(api_service, service)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.enable_service.assert_called_once_with(
            None, host='devstack001', binary='nova-compute')

    def test_service_disable(self):
        service = self.services.first()
        self.computeclient.disable_service.return_value = service

        api_service = api.nova.service_disable(
            self.request, 'devstack001', 'nova-compute')

        self.assertEqual(api_service, service)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.disable_service.assert_called_once_with(
            None, host='devstack001', binary='nova-compute',
            disabled_reason=None)

    def test_service_disable_with_reason(self):
        service = self.services.first()
        self.computeclient.disable_service.return_value = service

        api_service = api.nova.service_disable(
            self.request, 'devstack001', 'nova-compute',
            reason='maintenance')

        self.assertEqual(api_service, service)
        self.computeclient.disable_service.assert_called_once_with(
            None, host='devstack001', binary='nova-compute',
            disabled_reason='maintenance')


class HypervisorApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

        microversion_patcher = mock.patch.object(
            api.nova.sdk_utils, 'maximum_supported_microversion',
            return_value='2.87')
        self.mock_max_microversion = microversion_patcher.start()
        self.addCleanup(microversion_patcher.stop)

    def test_hypervisor_list(self):
        hypervisors = self.hypervisors.list()
        self.computeclient.hypervisors.return_value = iter(hypervisors)

        api_hypervisors = api.nova.hypervisor_list(self.request)

        self.assertEqual(len(hypervisors), len(api_hypervisors))
        self.assertIsInstance(api_hypervisors[0],
                              hypervisor_resource.Hypervisor)
        self.mock_computeclient.assert_called_once_with(self.request)
        # The usage fields are gone from 2.88 on, so the query must be capped.
        self.computeclient.hypervisors.assert_called_once_with(
            details=True, microversion='2.87')
        self.mock_max_microversion.assert_called_once_with(
            self.computeclient, '2.87')

    def test_hypervisor_list_undiscoverable_microversion(self):
        # When the endpoint does not advertise a microversion range the SDK
        # would fall back to 2.88, so the capped value is used instead.
        self.mock_max_microversion.return_value = None
        self.computeclient.hypervisors.return_value = iter([])

        api.nova.hypervisor_list(self.request)

        self.computeclient.hypervisors.assert_called_once_with(
            details=True, microversion='2.87')

    def test_hypervisor_stats(self):
        hypervisors = self.hypervisors.list()
        self.computeclient.hypervisors.return_value = iter(hypervisors)

        stats = api.nova.hypervisor_stats(self.request)

        self.assertEqual(len(hypervisors), stats['count'])
        self.assertEqual(
            sum(h.vcpus for h in hypervisors), stats['vcpus'])
        self.assertEqual(
            sum(h.vcpus_used for h in hypervisors), stats['vcpus_used'])
        self.assertEqual(
            sum(h.memory_size for h in hypervisors), stats['memory_size'])
        self.assertEqual(
            sum(h.memory_used for h in hypervisors), stats['memory_used'])
        self.assertEqual(
            sum(h.local_disk_size for h in hypervisors),
            stats['local_disk_size'])
        self.assertEqual(
            sum(h.local_disk_used for h in hypervisors),
            stats['local_disk_used'])
        self.assertEqual(
            sum(h.running_vms for h in hypervisors), stats['running_vms'])
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.hypervisors.assert_called_once_with(
            details=True, microversion='2.87')

    def test_hypervisor_stats_reuses_the_memoized_list(self):
        # The hypervisors panel renders the table and the summary in the same
        # request, which must not cost two detailed listings.
        self.computeclient.hypervisors.return_value = iter(
            self.hypervisors.list())

        hypervisors = api.nova.hypervisor_list(self.request)
        stats = api.nova.hypervisor_stats(self.request)

        self.assertEqual(len(hypervisors), stats['count'])
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.hypervisors.assert_called_once_with(
            details=True, microversion='2.87')

    def test_hypervisor_search(self):
        hypervisors = self.hypervisors.list()
        self.computeclient.hypervisors.return_value = iter(hypervisors)

        api_hypervisors = api.nova.hypervisor_search(self.request, 'devstack')

        self.assertEqual(len(hypervisors), len(api_hypervisors))
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.hypervisors.assert_called_once_with(
            details=True, hypervisor_hostname_pattern='devstack',
            with_servers=True, microversion='2.87')

    def test_hypervisor_search_without_servers(self):
        hypervisors = self.hypervisors.list()
        self.computeclient.hypervisors.return_value = iter(hypervisors)

        api.nova.hypervisor_search(self.request, 'devstack', servers=False)

        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.hypervisors.assert_called_once_with(
            details=True, hypervisor_hostname_pattern='devstack',
            with_servers=False, microversion='2.87')


class UsageApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

        # Clouds older than microversion 2.40 answer with the whole usage at
        # once; the tests that need the paginated behaviour turn this on.
        microversion_patcher = mock.patch.object(
            api.nova.sdk_utils, 'supports_microversion', return_value=False)
        self.mock_supports_microversion = microversion_patcher.start()
        self.addCleanup(microversion_patcher.stop)

    @staticmethod
    def _usage(project_id, instance_ids):
        return usage_resource.Usage(
            tenant_id=project_id,
            total_hours=1.0 * len(instance_ids),
            total_vcpus_usage=2.0 * len(instance_ids),
            total_memory_mb_usage=512.0 * len(instance_ids),
            total_local_gb_usage=10.0 * len(instance_ids),
            server_usages=[{'instance_id': instance_id, 'ended_at': None,
                            'vcpus': 2, 'memory_mb': 512, 'local_gb': 10,
                            'hours': 1.0, 'uptime': 3600}
                           for instance_id in instance_ids])

    def test_usage_get(self):
        usage = self.usages.first()
        self.computeclient.get_usage.return_value = usage

        ret_val = api.nova.usage_get(self.request, self.tenant.id,
                                     'start', 'end')

        self.assertIsInstance(ret_val, api.nova.NovaUsage)
        self.assertEqual(usage.project_id, ret_val.project_id)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.get_usage.assert_called_once_with(
            self.tenant.id, 'start', 'end')
        self.mock_supports_microversion.assert_called_once_with(
            self.computeclient, '2.40')

    def test_usage_get_paginated(self):
        # From microversion 2.40 on, a usage too big for the compute API page
        # size is split over several responses that have to be merged back.
        self.mock_supports_microversion.return_value = True
        self.computeclient.get_usage.side_effect = [
            self._usage(self.tenant.id, ['instance-1', 'instance-2']),
            self._usage(self.tenant.id, ['instance-3']),
            self._usage(self.tenant.id, []),
        ]

        ret_val = api.nova.usage_get(self.request, self.tenant.id,
                                     'start', 'end')

        self.assertEqual(['instance-1', 'instance-2', 'instance-3'],
                         [s.instance_id for s in ret_val.server_usages])
        self.assertEqual(3.0, ret_val.total_hours)
        self.assertEqual(6.0, ret_val.total_vcpus_usage)
        self.assertEqual(1536.0, ret_val.total_memory_mb_usage)
        self.assertEqual(30.0, ret_val.total_local_gb_usage)
        self.computeclient.get_usage.assert_has_calls([
            mock.call(self.tenant.id, 'start', 'end'),
            mock.call(self.tenant.id, 'start', 'end', marker='instance-2'),
            mock.call(self.tenant.id, 'start', 'end', marker='instance-3'),
        ])

    def test_usage_get_not_paginated_stops_after_one_call(self):
        self.computeclient.get_usage.return_value = self.usages.first()

        api.nova.usage_get(self.request, self.tenant.id, 'start', 'end')

        # A cloud below 2.40 ignores the marker and would answer with the very
        # same page again, so the marker must not be followed at all.
        self.computeclient.get_usage.assert_called_once_with(
            self.tenant.id, 'start', 'end')

    def test_usage_list(self):
        usages = self.usages.list()
        self.computeclient.usages.return_value = iter(usages)

        ret_val = api.nova.usage_list(self.request, 'start', 'end')

        self.assertEqual(len(usages), len(ret_val))
        for usage in ret_val:
            self.assertIsInstance(usage, api.nova.NovaUsage)
        self.assertEqual([u.project_id for u in usages],
                         [u.project_id for u in ret_val])
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.usages.assert_called_once_with(
            'start', 'end', detailed=1)

    def test_usage_list_merges_pages_of_the_same_project(self):
        # The SDK follows the pagination links itself, so a project split over
        # several pages arrives as several usages of the same project.
        self.computeclient.usages.return_value = iter([
            self._usage('project-1', ['instance-1']),
            self._usage('project-1', ['instance-2']),
            self._usage('project-2', ['instance-3']),
        ])

        ret_val = api.nova.usage_list(self.request, 'start', 'end')

        self.assertEqual(['project-1', 'project-2'],
                         [u.project_id for u in ret_val])
        self.assertEqual(['instance-1', 'instance-2'],
                         [s.instance_id for s in ret_val[0].server_usages])
        self.assertEqual(2.0, ret_val[0].total_hours)
        self.assertEqual(1.0, ret_val[1].total_hours)

    def test_usage_get_for_a_project_without_instances(self):
        # The compute API answers a project that ran nothing in the period
        # with an empty usage, so the SDK leaves every field at None. The
        # summary still has to be made of numbers, as the overview pages add
        # the summaries of several projects up.
        self.computeclient.get_usage.return_value = usage_resource.Usage()

        ret_val = api.nova.usage_get(self.request, self.tenant.id,
                                     'start', 'end')

        self.assertEqual({'instances': 0, 'memory_mb': 0, 'vcpus': 0,
                          'vcpu_hours': 0, 'local_gb': 0, 'disk_gb_hours': 0,
                          'memory_mb_hours': 0}, ret_val.get_summary())


class LimitsApiTests(test.APIMockTestCase):

    # What nova answers /limits with, so that the tests see the absolute
    # limits arrive under the names the compute API uses rather than the ones
    # the SDK reads them under.
    ABSOLUTE_LIMITS = {
        'maxImageMeta': 128,
        'maxPersonality': 5,
        'maxPersonalitySize': 10240,
        'maxSecurityGroupRules': 20,
        'maxSecurityGroups': 10,
        'maxServerGroupMembers': 10,
        'maxServerGroups': 10,
        'maxServerMeta': 128,
        'maxTotalCores': 20,
        'maxTotalFloatingIps': 10,
        'maxTotalInstances': 10,
        'maxTotalKeypairs': 100,
        'maxTotalRAMSize': 51200,
        'totalCoresUsed': 2,
        'totalFloatingIpsUsed': 0,
        'totalInstancesUsed': 2,
        'totalRAMUsed': 1024,
        'totalSecurityGroupsUsed': 0,
        'totalServerGroupsUsed': 0,
    }

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

    def _mock_limits(self, absolute):
        self.computeclient.get_limits.return_value = limits_resource.Limits(
            absolute=absolute)

    def test_absolute_limits(self):
        self._mock_limits(self.ABSOLUTE_LIMITS)

        ret_val = api.nova.tenant_absolute_limits(self.request)

        # The SDK offers a snake_case alias for every limit on top of the
        # compute API name; those must not reach the REST API response.
        self.assertEqual(self.ABSOLUTE_LIMITS, ret_val)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.get_limits.assert_called_once_with()

    def test_absolute_limits_names_match_the_sdk(self):
        # A limit the SDK knows about but Horizon does not list is dropped on
        # the floor, so the two have to be kept in step.
        declared = set(limits_resource.AbsoluteLimits._body_mapping())
        inherited = set(sdk_resource.Resource._body_mapping())
        self.assertEqual(declared - inherited, api.nova.ABSOLUTE_LIMIT_NAMES)

    def test_absolute_limits_reserved(self):
        self._mock_limits(self.ABSOLUTE_LIMITS)

        api.nova.tenant_absolute_limits(self.request, reserved=True)

        # novaclient sent reserved as 1 rather than as a boolean.
        self.computeclient.get_limits.assert_called_once_with(reserved=1)

    def test_absolute_limits_for_another_tenant(self):
        self._mock_limits(self.ABSOLUTE_LIMITS)

        api.nova.tenant_absolute_limits(self.request, reserved=True,
                                        tenant_id='another-tenant')

        self.computeclient.get_limits.assert_called_once_with(
            reserved=1, tenant_id='another-tenant')

    def test_absolute_limits_for_the_own_tenant(self):
        self._mock_limits(self.ABSOLUTE_LIMITS)

        api.nova.tenant_absolute_limits(self.request, reserved=True,
                                        tenant_id=self.request.user.tenant_id)

        # Nova does not allow to specify tenant_id for non-admin users even if
        # tenant_id matches a tenant_id of the user.
        self.computeclient.get_limits.assert_called_once_with(reserved=1)

    def test_absolute_limits_handle_unlimited(self):
        self._mock_limits({'maxTotalCores': -1, 'maxTotalInstances': 10})

        ret_val = api.nova.tenant_absolute_limits(self.request, reserved=True)

        self.assertEqual({'maxTotalCores': float('inf'),
                          'maxTotalInstances': 10}, ret_val)

    def test_absolute_limits_negative_used_workaround(self):
        self._mock_limits({'maxTotalCores': -1,
                           'maxTotalInstances': 10,
                           'totalInstancesUsed': -1,
                           'totalCoresUsed': -1,
                           'totalRAMUsed': -2048,
                           'totalSecurityGroupsUsed': 1,
                           'totalFloatingIpsUsed': 0})

        ret_val = api.nova.tenant_absolute_limits(self.request, reserved=True)

        self.assertEqual({'maxTotalCores': float('inf'),
                          'maxTotalInstances': 10,
                          'totalInstancesUsed': 0,
                          'totalCoresUsed': 0,
                          'totalRAMUsed': 0,
                          'totalSecurityGroupsUsed': 1,
                          'totalFloatingIpsUsed': 0}, ret_val)


class ServerGroupApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

        microversion_patcher = mock.patch.object(
            api.nova, 'get_microversion', return_value='2.60')
        self.mock_get_microversion = microversion_patcher.start()
        self.addCleanup(microversion_patcher.stop)

        maximum_patcher = mock.patch.object(
            api.nova.sdk_utils, 'maximum_supported_microversion',
            return_value='2.63')
        self.mock_maximum_microversion = maximum_patcher.start()
        self.addCleanup(maximum_patcher.stop)

    def test_server_group_list(self):
        server_groups = self.server_groups.list()
        self.computeclient.server_groups.return_value = iter(server_groups)

        ret_val = api.nova.server_group_list(self.request)

        self.assertEqual(server_groups, ret_val)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.server_groups.assert_called_once_with(
            microversion='2.63')

    def test_server_group_list_stays_below_the_policy_switch(self):
        # Nova swapped the policies list for a single policy string in 2.64
        # and the server groups panel reads the list, so a listing must not
        # be left to the version openstacksdk would pick on its own.
        self.computeclient.server_groups.return_value = iter([])

        api.nova.server_group_list(self.request)

        self.mock_maximum_microversion.assert_called_once_with(
            self.computeclient, '2.63')

    def test_server_group_create(self):
        servergroup = self.server_groups.first()
        kwargs = {'name': servergroup.name, 'policies': servergroup.policies}
        self.computeclient.create_server_group.return_value = servergroup

        ret_val = api.nova.server_group_create(self.request, **kwargs)

        self.assertEqual(servergroup, ret_val)
        self.mock_get_microversion.assert_called_once_with(
            self.request, 'servergroup_soft_policies')
        self.mock_computeclient.assert_called_once_with(self.request, '2.60')
        self.computeclient.create_server_group.assert_called_once_with(
            **kwargs)

    def test_server_group_delete(self):
        servergroup_id = self.server_groups.first().id

        ret_val = api.nova.server_group_delete(self.request, servergroup_id)

        self.assertIsNone(ret_val)
        # A group that is already gone has to keep raising, the delete action
        # reports it back to the user.
        self.computeclient.delete_server_group.assert_called_once_with(
            servergroup_id, ignore_missing=False)

    def test_server_group_get(self):
        servergroup = self.server_groups.first()
        self.computeclient.get_server_group.return_value = servergroup

        ret_val = api.nova.server_group_get(self.request, servergroup.id)

        self.assertEqual(servergroup, ret_val)
        self.mock_get_microversion.assert_called_once_with(
            self.request, 'servergroup_user_info')
        self.mock_computeclient.assert_called_once_with(self.request, '2.60')
        self.computeclient.get_server_group.assert_called_once_with(
            servergroup.id)

    def test_server_group_to_dict(self):
        # The panel reads members and policies; openstacksdk keeps the first
        # under member_ids and hangs a computed location off every resource.
        servergroup = server_group_resource.ServerGroup(
            id='1', name='server_group_1', policies=['anti-affinity'],
            members=['server-1', 'server-2'], metadata={},
            project_id='project-1', user_id='user-1')

        self.assertEqual({'id': '1',
                          'name': 'server_group_1',
                          'policies': ['anti-affinity'],
                          'members': ['server-1', 'server-2'],
                          'metadata': {},
                          'project_id': 'project-1',
                          'user_id': 'user-1'},
                         api.nova.server_group_to_dict(servergroup))


class VolumeAttachmentApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

        volume_get_patcher = mock.patch.object(api.nova.cinder, 'volume_get')
        self.mock_volume_get = volume_get_patcher.start()
        self.addCleanup(volume_get_patcher.stop)
        self.mock_volume_get.return_value = mock.Mock(multiattach=False)

    @staticmethod
    def _attachment(**kwargs):
        return volume_attachment_res.VolumeAttachment(
            server_id='server-1', id='vol-1', volumeId='vol-1',
            device='/dev/vdb', **kwargs)

    def test_instance_volume_attach(self):
        attachment = self._attachment()
        self.computeclient.create_volume_attachment.return_value = attachment

        ret_val = api.nova.instance_volume_attach(
            self.request, 'vol-1', 'server-1', '/dev/vdb')

        self.assertEqual(attachment, ret_val)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.create_volume_attachment.assert_called_once_with(
            'server-1', 'vol-1', device='/dev/vdb')

    def test_instance_volume_attach_without_a_device(self):
        self.computeclient.create_volume_attachment.return_value = \
            self._attachment()

        api.nova.instance_volume_attach(self.request, 'vol-1', 'server-1',
                                        None)

        # Nova names the device itself when it is not given one, and the SDK
        # would otherwise send an explicit null.
        self.computeclient.create_volume_attachment.assert_called_once_with(
            'server-1', 'vol-1')

    @mock.patch.object(api.nova, 'get_microversion')
    def test_instance_volume_attach_multiattach(self, mock_get_microversion):
        self.mock_volume_get.return_value = mock.Mock(multiattach=True)
        mock_get_microversion.return_value = '2.67'
        self.computeclient.create_volume_attachment.return_value = \
            self._attachment()

        api.nova.instance_volume_attach(self.request, 'vol-1', 'server-1',
                                        '/dev/vdb')

        mock_get_microversion.assert_called_once_with(self.request,
                                                      'multiattach')
        self.mock_computeclient.assert_called_once_with(self.request, '2.67')

    @mock.patch.object(api.nova, 'get_microversion')
    def test_instance_volume_attach_multiattach_unsupported(
            self, mock_get_microversion):
        self.mock_volume_get.return_value = mock.Mock(multiattach=True)
        mock_get_microversion.return_value = None

        self.assertRaises(api.nova.VolumeMultiattachNotSupported,
                          api.nova.instance_volume_attach,
                          self.request, 'vol-1', 'server-1', '/dev/vdb')

        self.computeclient.create_volume_attachment.assert_not_called()

    def test_instance_volume_detach(self):
        ret_val = api.nova.instance_volume_detach(self.request, 'server-1',
                                                  'vol-1')

        self.assertIsNone(ret_val)
        self.computeclient.delete_volume_attachment.assert_called_once()
        args, kwargs = self.computeclient.delete_volume_attachment.call_args
        server, volume = args
        # Handing the server over as a resource rather than as an id keeps
        # the SDK from fetching it to tell the two ids apart.
        self.assertIsInstance(server, sdk_server_resource.Server)
        self.assertEqual('server-1', server.id)
        self.assertEqual('vol-1', volume)
        self.assertEqual({'ignore_missing': False}, kwargs)

    @mock.patch.object(api.nova.cinder, 'cinderclient')
    def test_instance_volumes_list(self, mock_cinderclient):
        attachment = self._attachment()
        self.computeclient.volume_attachments.return_value = iter([attachment])
        volume_data = mock.Mock()
        volume_data.name = 'my-volume'
        mock_cinderclient.return_value.volumes.get.return_value = volume_data

        ret_val = api.nova.instance_volumes_list(self.request, 'server-1')

        self.assertEqual([attachment], ret_val)
        # The attachment carries the name of the volume it attaches, which
        # the compute API does not report.
        self.assertEqual('my-volume', ret_val[0].name)
        self.computeclient.volume_attachments.assert_called_once_with(
            'server-1')
        mock_cinderclient.return_value.volumes.get.assert_called_once_with(
            'vol-1')

    def test_volume_attachment_to_dict(self):
        # The compute API reports the server id, but the SDK takes it from
        # the request path rather than from the response body.
        self.assertEqual({'id': 'vol-1',
                          'volumeId': 'vol-1',
                          'device': '/dev/vdb',
                          'serverId': 'server-1'},
                         api.nova.volume_attachment_to_dict(
                             self._attachment()))

    def test_volume_attachment_to_dict_keeps_the_id_without_one(self):
        # Nova dropped the id field in microversion 2.89, where it was
        # replaced by attachment_id and bdm_uuid. The SDK falls back to the
        # volume id, which is what the id held, and Horizon reads it as one.
        attachment = volume_attachment_res.VolumeAttachment(
            server_id='server-1', volumeId='vol-1', device='/dev/vdb',
            attachment_id='att-1', bdm_uuid='bdm-1',
            delete_on_termination=False)

        self.assertEqual('vol-1',
                         api.nova.volume_attachment_to_dict(attachment)['id'])


class ServerInterfaceApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _interface(**kwargs):
        return server_interface_resource.ServerInterface(
            server_id='server-1', port_id='port-1', net_id='net-1',
            mac_addr='aa:bb:cc:dd:ee:ff', port_state='ACTIVE', **kwargs)

    def test_interface_attach_by_port(self):
        interface = self._interface()
        self.computeclient.create_server_interface.return_value = interface

        ret_val = api.nova.interface_attach(self.request, 'server-1',
                                            port_id='port-1')

        self.assertEqual(interface, ret_val)
        self.mock_computeclient.assert_called_once_with(self.request)
        self.computeclient.create_server_interface.assert_called_once_with(
            'server-1', port_id='port-1')

    def test_interface_attach_by_network(self):
        self.computeclient.create_server_interface.return_value = \
            self._interface()

        api.nova.interface_attach(self.request, 'server-1', net_id='net-1')

        self.computeclient.create_server_interface.assert_called_once_with(
            'server-1', net_id='net-1')

    def test_interface_attach_with_a_fixed_ip(self):
        self.computeclient.create_server_interface.return_value = \
            self._interface()

        api.nova.interface_attach(self.request, 'server-1', net_id='net-1',
                                  fixed_ip='10.0.0.5')

        # The compute API takes a list of addresses where the form offers a
        # single one.
        self.computeclient.create_server_interface.assert_called_once_with(
            'server-1', net_id='net-1',
            fixed_ips=[{'ip_address': '10.0.0.5'}])

    def test_interface_attach_sends_nothing_it_was_not_given(self):
        # Attaching by network leaves the port out and the other way around.
        # Nova matches the body against a schema that takes no nulls, so an
        # attribute without a value has to be left out rather than sent as
        # one.
        self.computeclient.create_server_interface.return_value = \
            self._interface()

        api.nova.interface_attach(self.request, 'server-1', port_id=None,
                                  net_id='net-1', fixed_ip=None)

        self.computeclient.create_server_interface.assert_called_once_with(
            'server-1', net_id='net-1')

    def test_interface_detach(self):
        ret_val = api.nova.interface_detach(self.request, 'server-1',
                                            'port-1')

        self.assertIsNone(ret_val)
        # An interface that is already gone has to keep raising, the form
        # reports it back to the user.
        self.computeclient.delete_server_interface.assert_called_once_with(
            'port-1', server='server-1', ignore_missing=False)


class ServerActionApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

        microversion_patcher = mock.patch.object(
            api.nova, 'get_microversion', return_value='2.60')
        self.mock_get_microversion = microversion_patcher.start()
        self.addCleanup(microversion_patcher.stop)

    def test_plain_actions(self):
        # The actions that take nothing but the server and answer with
        # nothing, so that each one is pinned to the proxy method it calls.
        actions = [
            ('server_pause', 'pause_server'),
            ('server_unpause', 'unpause_server'),
            ('server_suspend', 'suspend_server'),
            ('server_resume', 'resume_server'),
            ('server_shelve', 'shelve_server'),
            ('server_unshelve', 'unshelve_server'),
            ('server_start', 'start_server'),
            ('server_stop', 'stop_server'),
            ('server_migrate', 'migrate_server'),
            ('server_confirm_resize', 'confirm_server_resize'),
            ('server_revert_resize', 'revert_server_resize'),
            ('server_unrescue', 'unrescue_server'),
        ]
        for api_name, proxy_name in actions:
            with self.subTest(action=api_name):
                self.computeclient.reset_mock()

                ret_val = getattr(api.nova, api_name)(self.request, 'server-1')

                self.assertIsNone(ret_val)
                getattr(self.computeclient,
                        proxy_name).assert_called_once_with('server-1')

    def test_server_reboot(self):
        api.nova.server_reboot(self.request, 'server-1')

        self.computeclient.reboot_server.assert_called_once_with('server-1',
                                                                 'HARD')

    def test_server_soft_reboot(self):
        api.nova.server_reboot(self.request, 'server-1', soft_reboot=True)

        self.computeclient.reboot_server.assert_called_once_with('server-1',
                                                                 'SOFT')

    def test_server_delete(self):
        api.nova.server_delete(self.request, 'server-1')

        # A server that is already gone has to keep raising, the delete
        # action reports it back to the user.
        self.computeclient.delete_server.assert_called_once_with(
            'server-1', ignore_missing=False)
        # The listing view reads this back to notice its own deletion.
        self.assertEqual('server-1', self.request.session['server_deleted'])

    def test_server_lock(self):
        api.nova.server_lock(self.request, 'server-1')

        self.mock_get_microversion.assert_called_once_with(
            self.request, 'locked_attribute')
        self.mock_computeclient.assert_called_once_with(self.request, '2.60')
        self.computeclient.lock_server.assert_called_once_with('server-1')

    def test_server_unlock(self):
        api.nova.server_unlock(self.request, 'server-1')

        self.mock_get_microversion.assert_called_once_with(
            self.request, 'locked_attribute')
        self.computeclient.unlock_server.assert_called_once_with('server-1')

    def test_server_rescue(self):
        api.nova.server_rescue(self.request, 'server-1', password='secret',
                               image='image-1')

        self.mock_get_microversion.assert_called_once_with(
            self.request, 'rescue_instance_volume_based')
        self.computeclient.rescue_server.assert_called_once_with(
            'server-1', admin_pass='secret', image='image-1')

    def test_server_live_migrate(self):
        api.nova.server_live_migrate(self.request, 'server-1', 'host-1',
                                     block_migration=True,
                                     disk_over_commit=True)

        self.mock_get_microversion.assert_called_once_with(self.request,
                                                           'live_migrate')
        self.computeclient.live_migrate_server.assert_called_once_with(
            'server-1', host='host-1', block_migration=True,
            disk_over_commit=True)

    def test_server_change_password(self):
        api.nova.server_change_password(self.request, 'server-1', 'secret')

        self.computeclient.change_server_password.assert_called_once_with(
            'server-1', 'secret')

    def test_server_metadata_update(self):
        api.nova.server_metadata_update(self.request, 'server-1',
                                        {'foo': 'bar'})

        # The SDK takes the metadata as keyword arguments.
        self.computeclient.set_server_metadata.assert_called_once_with(
            'server-1', foo='bar')

    def test_server_metadata_delete(self):
        api.nova.server_metadata_delete(self.request, 'server-1', ['a', 'b'])

        self.computeclient.delete_server_metadata.assert_called_once_with(
            'server-1', ['a', 'b'])

    def test_server_console_output(self):
        self.computeclient.get_server_console_output.return_value = {
            'output': 'this\nis\ncool'}

        ret_val = api.nova.server_console_output(self.request, 'server-1',
                                                 tail_length=3)

        # The SDK answers with the whole action response where the console
        # views and the REST API read the log as text.
        self.assertEqual('this\nis\ncool', ret_val)
        self.computeclient.get_server_console_output.assert_called_once_with(
            'server-1', length=3)

    def test_server_console_output_without_any(self):
        self.computeclient.get_server_console_output.return_value = {}

        self.assertEqual('', api.nova.server_console_output(self.request,
                                                            'server-1'))

    def test_get_password(self):
        self.computeclient.get_server_password.return_value = 'ciphered'

        ret_val = api.nova.get_password(self.request, 'server-1')

        self.assertEqual('ciphered', ret_val)
        self.computeclient.get_server_password.assert_called_once_with(
            'server-1')

    @mock.patch.object(api.nova.nova_crypto, 'decrypt_password')
    def test_get_password_with_a_private_key(self, mock_decrypt):
        # Horizon decrypts in the browser and never passes a key, but the
        # argument is public and the SDK only reads the ciphered password.
        self.computeclient.get_server_password.return_value = 'ciphered'
        mock_decrypt.return_value = 'plain'

        ret_val = api.nova.get_password(self.request, 'server-1', 'a-key')

        self.assertEqual('plain', ret_val)
        mock_decrypt.assert_called_once_with('a-key', 'ciphered')

    @mock.patch.object(api.nova.sdk_server, 'Server')
    def test_snapshot_create(self, mock_server):
        mock_server.return_value.create_image.return_value = 'image-1'

        ret_val = api.nova.snapshot_create(self.request, 'server-1', 'snap')

        # The REST API hands the image id straight to the browser, where
        # create_server_image would have looked the image up in glance only
        # to return a resource.
        self.assertEqual('image-1', ret_val)
        mock_server.assert_called_once_with(id='server-1')
        mock_server.return_value.create_image.assert_called_once_with(
            self.computeclient, 'snap')


class ConsoleApiTests(test.APIMockTestCase):

    def setUp(self):
        super().setUp()
        self.computeclient = mock.create_autospec(
            compute_v2.Proxy, instance=True)
        patcher = mock.patch.object(
            api._nova, 'computeclient', return_value=self.computeclient)
        self.mock_computeclient = patcher.start()
        self.addCleanup(patcher.stop)

        microversion = api_versions.APIVersion('2.53')
        microversion_patcher = mock.patch.object(
            api.nova, 'get_microversion', return_value=microversion)
        self.mock_get_microversion = microversion_patcher.start()
        self.addCleanup(microversion_patcher.stop)

    def test_consoles(self):
        # Every console type now goes through the remote-consoles API, which
        # the compute API has offered since microversion 2.6 in place of the
        # os-get*Console actions it dropped there.
        consoles = [
            ('server_vnc_console', self.servers.vnc_console_data,
             api.nova.VNCConsole, 'novnc'),
            ('server_spice_console', self.servers.spice_console_data,
             api.nova.SPICEConsole, 'spice-html5'),
            ('server_rdp_console', self.servers.rdp_console_data,
             api.nova.RDPConsole, 'rdp-html5'),
            ('server_serial_console', self.servers.serial_console_data,
             api.nova.SerialConsole, 'serial'),
        ]
        for api_name, console, wrapper, console_type in consoles:
            with self.subTest(console=api_name):
                self.computeclient.reset_mock()
                self.mock_computeclient.reset_mock()
                self.computeclient.create_server_remote_console \
                    .return_value = console

                ret_val = getattr(api.nova, api_name)(self.request,
                                                      'server-1')

                self.assertIsInstance(ret_val, wrapper)
                self.assertEqual(console.url, ret_val.url)
                self.assertEqual(console.type, ret_val.type)
                self.mock_computeclient.assert_called_once_with(
                    self.request, None)
                self.computeclient.create_server_remote_console \
                    .assert_called_once_with('server-1', type=console_type)

    def test_server_vnc_console_with_another_type(self):
        self.computeclient.create_server_remote_console.return_value = \
            self.servers.vnc_console_data

        api.nova.server_vnc_console(self.request, 'server-1', 'xvpvnc')

        self.computeclient.create_server_remote_console \
            .assert_called_once_with('server-1', type='xvpvnc')

    def test_server_mks_console(self):
        self.computeclient.create_server_remote_console.return_value = \
            self.servers.mks_console_data

        ret_val = api.nova.server_mks_console(self.request, 'server-1')

        self.assertIsInstance(ret_val, api.nova.MKSConsole)
        self.assertEqual(self.servers.mks_console_data.url, ret_val.url)
        # The compute API only grew the MKS console in microversion 2.8.
        self.mock_get_microversion.assert_called_once_with(
            self.request, 'remote_console_mks')
        self.mock_computeclient.assert_called_once_with(
            self.request, api_versions.APIVersion('2.53'))
        self.computeclient.create_server_remote_console \
            .assert_called_once_with('server-1', type='webmks')
