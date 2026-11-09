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
import contextlib
from random import choice
from unittest import mock


from django.test.utils import override_settings
from keystoneclient.v3 import credentials

from horizon import exceptions

from openstack_dashboard import api
from openstack_dashboard import policy
from openstack_dashboard.test import helpers as test


class RoleAPITests(test.APIMockTestCase):
    def setUp(self):
        super().setUp()
        self.role = self.roles.member
        self.roles = self.roles.list()

    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_remove_tenant_user(self, mock_keystoneclient):
        """Tests api.keystone.remove_tenant_user

        Verifies that remove_tenant_user is called with the right arguments
        after iterating the user's roles.
        """
        keystoneclient = mock_keystoneclient.return_value
        tenant = self.tenants.first()

        keystoneclient.roles.roles_for_user.return_value = self.roles
        keystoneclient.roles.revoke.side_effect = [None for role in self.roles]

        api.keystone.remove_tenant_user(self.request, tenant.id, self.user.id)

        keystoneclient.roles.roles_for_user.assert_called_once_with(
            self.user.id, tenant.id)
        keystoneclient.roles.revoke.assert_has_calls(
            [mock.call(role.id,
                       domain=None,
                       group=None,
                       project=tenant.id,
                       user=self.user.id)
             for role in self.roles]
        )

    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_get_default_role(self, mock_keystoneclient):
        keystoneclient = mock_keystoneclient.return_value
        keystoneclient.roles.list.return_value = self.roles

        role = api.keystone.get_default_role(self.request)
        self.assertEqual(self.role, role)

        # Verify that a second call doesn't hit the API again,
        # so we use assert_called_once_with() here.
        role = api.keystone.get_default_role(self.request)
        keystoneclient.roles.list.assert_called_once_with()

    @mock.patch.object(api.keystone, 'keystoneclient')
    @mock.patch.object(api.keystone, 'DEFAULT_ROLE', new=None)
    def test_get_case_insensitive_default_role(self, mock_keystoneclient):
        def convert_to_random_case(role_):
            new_name = list()
            for char in list(role_.name):
                new_name.append(getattr(char, choice(["lower", "upper"]))())
            role_.name = role_._info["name"] = "".join(new_name)
            return role_
        keystoneclient = mock_keystoneclient.return_value
        keystoneclient.roles.list.return_value = list()
        for role in self.roles:
            role = convert_to_random_case(role)
            keystoneclient.roles.list.return_value.append(role)
        role = api.keystone.get_default_role(self.request)
        self.assertEqual(self.role.name.lower(), role.name.lower())
        # Verify that a second call doesn't hit the API again,
        # so we use assert_called_once_with() here.
        api.keystone.get_default_role(self.request)
        keystoneclient.roles.list.assert_called_once_with()


class ServiceAPITests(test.APIMockTestCase):
    @override_settings(OPENSTACK_KEYSTONE_ENDPOINT_TYPE='internalURL')
    def test_service_wrapper_for_keystone_endpoint_type(self):
        catalog = self.service_catalog
        identity_data = api.base.get_service_from_catalog(catalog, "identity")
        # 'Service' class below requires 'id', so populate it here.
        identity_data['id'] = 1
        service = api.keystone.Service(identity_data, "RegionOne")
        self.assertEqual("identity (native backend)", str(service))
        self.assertEqual("RegionOne", service.region)
        self.assertEqual("http://int.keystone.example.com/identity/v3",
                         service.url)
        self.assertEqual("http://public.keystone.example.com/identity/v3",
                         service.public_url)
        self.assertEqual("int.keystone.example.com", service.host)
        # Verify that the behavior of other services wanting public endpoint
        self.test_service_wrapper_service_in_region_for_public_endpoint_type()

    @override_settings(OPENSTACK_ENDPOINT_TYPE='internalURL')
    def test_service_wrapper_for_internal_endpoint_type(self):
        catalog = self.service_catalog
        identity_data = api.base.get_service_from_catalog(catalog, "identity")
        # 'Service' class below requires 'id', so populate it here.
        identity_data['id'] = 1
        service = api.keystone.Service(identity_data, "RegionOne")
        self.assertEqual("identity (native backend)", str(service))
        self.assertEqual("RegionOne", service.region)
        self.assertEqual("http://int.keystone.example.com/identity/v3",
                         service.url)
        self.assertEqual("http://public.keystone.example.com/identity/v3",
                         service.public_url)
        self.assertEqual("int.keystone.example.com", service.host)

    @override_settings(OPENSTACK_ENDPOINT_TYPE='publicURL')
    def test_service_wrapper_for_public_endpoint_type(self):
        catalog = self.service_catalog
        identity_data = api.base.get_service_from_catalog(catalog, "identity")
        # 'Service' class below requires 'id', so populate it here.
        identity_data['id'] = 1
        service = api.keystone.Service(identity_data, "RegionOne")
        self.assertEqual("identity (native backend)", str(service))
        self.assertEqual("RegionOne", service.region)
        self.assertEqual("http://public.keystone.example.com/identity/v3",
                         service.url)
        self.assertEqual("http://public.keystone.example.com/identity/v3",
                         service.public_url)
        self.assertEqual("public.keystone.example.com", service.host)

    @override_settings(OPENSTACK_ENDPOINT_TYPE='internalURL')
    def test_service_wrapper_in_region_for_internal_endpoint_type(self):
        catalog = self.service_catalog
        compute_data = api.base.get_service_from_catalog(catalog, "compute")
        # 'Service' class below requires 'id', so populate it here.
        compute_data['id'] = 1
        service = api.keystone.Service(compute_data, 'RegionTwo')
        self.assertEqual("compute", str(service))
        self.assertEqual("RegionTwo", service.region)
        self.assertEqual("http://int.nova2.example.com:8774/v2",
                         service.url)
        self.assertEqual("http://public.nova2.example.com:8774/v2",
                         service.public_url)
        self.assertEqual("int.nova2.example.com", service.host)

    @override_settings(OPENSTACK_ENDPOINT_TYPE='publicURL')
    def test_service_wrapper_service_in_region_for_public_endpoint_type(self):
        catalog = self.service_catalog
        compute_data = api.base.get_service_from_catalog(catalog, "compute")
        # 'Service' class below requires 'id', so populate it here.
        compute_data['id'] = 1
        service = api.keystone.Service(compute_data, 'RegionTwo')
        self.assertEqual("compute", str(service))
        self.assertEqual("RegionTwo", service.region)
        self.assertEqual("http://public.nova2.example.com:8774/v2",
                         service.url)
        self.assertEqual("http://public.nova2.example.com:8774/v2",
                         service.public_url)
        self.assertEqual("public.nova2.example.com", service.host)


class APIVersionTests(test.APIMockTestCase):
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_get_identity_api_version(self, mock_keystoneclient):
        keystoneclient = mock_keystoneclient.return_value
        endpoint_data = mock.Mock()
        endpoint_data.api_version = (3, 10)
        keystoneclient.session.get_endpoint_data.return_value = endpoint_data
        api_version = api.keystone.get_identity_api_version(self.request)
        keystoneclient.session.get_endpoint_data.assert_called_once_with(
            service_type='identity')
        self.assertEqual((3, 10), api_version)


class ApplicationCredentialsAPITests(test.APIMockTestCase):

    @mock.patch.object(policy, 'check')
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_application_credential_create_domain_token_removed(
            self, mock_keystoneclient, mock_policy):
        self.request.session['domain_token'] = 'some_token'
        mock_policy.return_value = False
        api.keystone.application_credential_create(self.request, None)
        mock_keystoneclient.assert_called_once_with(
            self.request, force_scoped=True)

    @mock.patch.object(policy, 'check')
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_application_credential_create_domain_token_not_removed_policy_true(
            self, mock_keystoneclient, mock_policy):
        self.request.session['domain_token'] = 'some_token'
        mock_policy.return_value = True
        api.keystone.application_credential_create(self.request, None)
        mock_keystoneclient.assert_called_once_with(
            self.request, force_scoped=True)

    @mock.patch.object(policy, 'check')
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_application_credential_create_domain_token_not_removed_no_token(
            self, mock_keystoneclient, mock_policy):
        mock_policy.return_value = True
        api.keystone.application_credential_create(self.request, None)
        mock_keystoneclient.assert_called_once_with(
            self.request, force_scoped=True)

    @mock.patch.object(policy, 'check')
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_application_credential_create_domain_token_not_removed_no_project(
            self, mock_keystoneclient, mock_policy):
        self.request.session['domain_token'] = 'some_token'
        mock_policy.return_value = True
        self.request.user.project_id = None
        api.keystone.application_credential_create(self.request, None)
        mock_keystoneclient.assert_called_once_with(
            self.request, force_scoped=True)


class CredentialsAPITests(test.APIMockTestCase):
    """The PATCH body is what keystone validates, so assert on the body.

    Mocking api.keystone.credential_update() away, as the panel tests do,
    cannot catch a mismatch with the keystoneclient contract or an attribute
    leaking into the request.
    """

    def _patch_body(self, blob):
        """Return the body keystoneclient would PATCH for this blob."""
        manager = credentials.CredentialManager(mock.Mock())
        captured = {}

        def fake_update(url, body, key, method=None):
            captured['url'] = url
            captured['body'] = body
            captured['method'] = method
            return mock.Mock()

        manager._update = fake_update
        client = mock.Mock()
        client.credentials = manager
        with mock.patch.object(api.keystone, 'keystoneclient',
                               return_value=client):
            api.keystone.credential_update(self.request, 'cred1', blob)
        return captured

    def test_update_patches_the_blob_alone(self):
        captured = self._patch_body('NEWBLOB')
        # type, user_id and project_id are immutable and keystone rejects a
        # body carrying them with HTTP 400.
        self.assertEqual({'credential': {'blob': 'NEWBLOB'}},
                         captured['body'])
        self.assertEqual('PATCH', captured['method'])
        self.assertEqual('/credentials/cred1', captured['url'])


class IdentityAdminClientTests(test.APIMockTestCase):
    """Which token the admin Keystone client sends a domain manager with.

    A domain manager is not a system admin, so identity:admin_required
    fails for it. Its domain scoped token is bounded to its own domain by
    keystone, which is the authority on what the call may read or change.
    """

    @staticmethod
    def _policy_check(admin_required):
        """Answer the two identity checks keystoneclient() makes."""

        def check(actions, request, target=None):
            (scope, action), = actions
            return {
                'admin_required': admin_required,
                'admin_and_matching_domain_id': True,
            }[action]

        return mock.patch.object(policy, 'check', side_effect=check)

    def _call_admin_client(self):
        client_class = mock.Mock()
        patchers = [
            self._policy_check(admin_required=False),
            mock.patch.object(api.keystone, '_get_endpoint_url',
                              return_value='http://keystone.example.com'),
            mock.patch.object(api.keystone.VERSIONS, 'get_active_version',
                              return_value={'client': client_class}),
        ]
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            api.keystone.keystoneclient(self.request, admin=True)
        return client_class

    @override_settings(OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT=True,
                       OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN=True)
    def test_domain_scoped_token_is_not_rejected(self):
        self.request.session['domain_token'] = mock.Mock(
            auth_token='domain-token')
        client_class = self._call_admin_client()
        session = client_class.Client.call_args.kwargs['session']
        # The domain scoped token is what reaches keystone.
        self.assertEqual('domain-token', session.auth.token)

    @override_settings(OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT=True,
                       OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN=True)
    def test_project_scoped_token_is_still_rejected(self):
        with self.assertRaises(exceptions.NotAuthorized):
            self._call_admin_client()


class DomainListTests(test.APIMockTestCase):
    """domain_list() must not pin the project scoped token for everyone.

    A system admin keeps the project scoped token and sees every domain. A
    domain manager must use its domain scoped token, which keystone bounds
    to its own domain, or the listing is rejected even though the
    identity:list_domains check passed.
    """

    @mock.patch.object(policy, 'check')
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_domain_manager_keeps_its_domain_scoped_token(
            self, mock_keystoneclient, mock_policy):
        mock_policy.return_value = False
        mock_keystoneclient.return_value.domains.list.return_value = \
            ['domain']
        domains = api.keystone.domain_list(self.request)
        mock_policy.assert_called_once_with(
            (("identity", "admin_required"),), self.request,
            allow_domain_scope=False)
        mock_keystoneclient.assert_called_once_with(
            self.request, admin=True, force_scoped=False)
        self.assertEqual(['domain'], domains)

    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_domain_admin_keeps_its_domain_scoped_token(
            self, mock_keystoneclient):
        """A domain admin is not a cloud admin.

        admin_required is role:admin, which a user holding admin on its
        domain satisfies through the domain scoped token. Only the
        project scoped answer tells it apart from a cloud admin, and
        taking the combined one pins the project scoped token, which
        keystone rejects for identity:list_domains.
        """
        mock_keystoneclient.return_value.domains.list.return_value = \
            ['domain']

        def check(actions, request, target=None, allow_domain_scope=True):
            # admin only through the domain token, as for a user holding
            # manager on its project and admin on its domain.
            return allow_domain_scope

        with mock.patch.object(policy, 'check', side_effect=check):
            domains = api.keystone.domain_list(self.request)
        mock_keystoneclient.assert_called_once_with(
            self.request, admin=True, force_scoped=False)
        self.assertEqual(['domain'], domains)

    @mock.patch.object(policy, 'check')
    @mock.patch.object(api.keystone, 'keystoneclient')
    def test_system_admin_pins_the_project_scoped_token(
            self, mock_keystoneclient, mock_policy):
        mock_policy.return_value = True
        mock_keystoneclient.return_value.domains.list.return_value = \
            ['domain']
        domains = api.keystone.domain_list(self.request)
        mock_keystoneclient.assert_called_once_with(
            self.request, admin=True, force_scoped=True)
        self.assertEqual(['domain'], domains)


class KeystoneClientDomainScopeTests(test.TestCase):
    """A domain-scoped token must not be pre-rejected for admin calls."""

    def _scope(self, project_id):
        self.request.user.token.domain = {'id': 'domain-id'}
        self.request.user.token.project = {'id': project_id}

    @override_settings(
        OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT=True,
        OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN=True,
        POLICY_CHECK_FUNCTION=lambda *a, **k: False)
    def test_admin_call_allowed_for_domain_scoped_token(self):
        self._scope(None)
        with mock.patch.object(
                api.keystone.VERSIONS, 'get_active_version',
                return_value={'client': mock.Mock()}), \
                mock.patch.object(api.keystone, '_get_endpoint_url',
                                  return_value='http://keystone.example/v3'):
            api.keystone.keystoneclient(self.request, admin=True)

    @override_settings(
        OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT=True,
        OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN=True,
        POLICY_CHECK_FUNCTION=lambda *a, **k: False)
    def test_admin_call_blocked_for_project_scoped_token(self):
        self._scope('project-id')
        with mock.patch.object(
                api.keystone.VERSIONS, 'get_active_version',
                return_value={'client': mock.Mock()}), \
                mock.patch.object(api.keystone, '_get_endpoint_url',
                                  return_value='http://keystone.example/v3'):
            self.assertRaises(exceptions.NotAuthorized,
                              api.keystone.keystoneclient,
                              self.request, admin=True)
