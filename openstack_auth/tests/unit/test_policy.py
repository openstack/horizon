# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import datetime
import json
import os
import shutil
import tempfile
from unittest import mock
from unittest import skip
import uuid

from django import http
from django import test
from keystoneauth1.access import access

from openstack_auth import policy
from openstack_auth import user
from openstack_auth import utils


# The 'target.'-prefixed keys keystone's SRBAC rules read, e.g. the
# domain_id:%(target.domain_id)s clause of identity:list_users. Only a
# domain scoped token carries a domain_id to match them against.
_DOMAIN_TARGET_KEYS = (
    'target.domain_id',
    'target.domain.id',
    'target.project.domain_id',
    'target.user.domain_id',
    'target.group.domain_id',
)


def _domain_scoped_access_info(domain_id, role_name):
    """Build the access info of a token scoped to a domain.

    Mirrors what keystone issues for a domain scoped login: the token
    carries a domain scope and no project scope, and lists the roles the
    user holds on that domain.
    """
    token = {
        'methods': ['password'],
        'expires_at': (datetime.datetime.now(datetime.timezone.utc) +
                       datetime.timedelta(hours=1)).isoformat(),
        'domain': {'id': domain_id, 'name': 'domain'},
        'user': {
            'id': uuid.uuid4().hex,
            'name': 'domain_manager',
            'password_expires_at': None,
            'domain': {'id': domain_id, 'name': 'domain'},
        },
        'roles': [{'id': uuid.uuid4().hex, 'name': role_name}],
        'catalog': [{
            'type': 'identity',
            'id': uuid.uuid4().hex,
            'endpoints': [{
                'id': uuid.uuid4().hex,
                'interface': 'public',
                'region': 'RegionOne',
                'url': 'http://keystone.example.com/identity/v3',
            }],
        }],
    }
    return access.create(resp=mock.Mock(headers={}), body={'token': token})


def _checked_target(request):
    """Run a policy check and return the target dict it evaluated."""
    captured = {}

    def record(enforcer_scope, action, target, credentials):
        captured.update(target)
        return True

    with mock.patch.object(policy, '_check_credentials',
                           autospec=True, side_effect=record):
        policy.check((("identity", "identity:list_users"),), request=request)
    return captured


class PolicyLoaderTestCase(test.TestCase):
    def test_policy_file_load(self):
        policy.reset()
        enforcer = policy._get_enforcer()
        self.assertEqual(2, len(enforcer))
        self.assertIn('identity', enforcer)
        self.assertIn('compute', enforcer)

    @test.override_settings(
        POLICY_FILES={
            'dinosaur': 'no_godzilla.json',
        }
    )
    def test_nonexisting_policy_file_load(self):
        policy.reset()
        enforcer = policy._get_enforcer()
        self.assertEqual(0, len(enforcer))

    def test_policy_reset(self):
        policy._get_enforcer()
        self.assertEqual(2, len(policy._ENFORCER))
        policy.reset()
        self.assertIsNone(policy._ENFORCER)


class PolicyTestCase(test.TestCase):
    _roles = []

    def setUp(self):
        mock_user = user.User(id=1, roles=self._roles)
        patcher = mock.patch('openstack_auth.utils.get_user',
                             return_value=mock_user)
        self.MockClass = patcher.start()
        self.addCleanup(patcher.stop)
        self.request = http.HttpRequest()


class PolicyTestCaseNonAdmin(PolicyTestCase):
    _roles = [{'id': '1', 'name': 'member'}]

    def test_check_admin_required_false(self):
        policy.reset()
        value = policy.check((("identity", "admin_required"),),
                             request=self.request)
        self.assertFalse(value)

    def test_check_identity_rule_not_found_false(self):
        policy.reset()
        value = policy.check((("identity", "i_dont_exist"),),
                             request=self.request)
        # this should fail because the default check for
        # identity is admin_required
        self.assertFalse(value)

    def test_check_nova_context_is_admin_false(self):
        policy.reset()
        value = policy.check((("compute", "context_is_admin"),),
                             request=self.request)
        self.assertFalse(value)

    def test_compound_check_false(self):
        policy.reset()
        value = policy.check((("identity", "admin_required"),
                              ("identity", "identity:default"),),
                             request=self.request)
        self.assertFalse(value)

    def test_scope_not_found(self):
        policy.reset()
        value = policy.check((("dummy", "default"),),
                             request=self.request)
        self.assertTrue(value)


@test.override_settings(
    POLICY_FILES={
        'no_default': 'no_default_policy.json',
        'with_default': 'with_default_policy.json',
    }
)
class PolicyTestCheckCredentials(PolicyTestCase):
    _roles = [{'id': '1', 'name': 'member'}]

    def setUp(self):
        mock_user = user.User(id=1, roles=self._roles,
                              user_domain_id='admin_domain_id')
        patcher = mock.patch('openstack_auth.utils.get_user',
                             return_value=mock_user)
        self.MockClass = patcher.start()
        self.addCleanup(patcher.stop)
        self.request = http.HttpRequest()

    def test_check_credentials(self):
        policy.reset()
        enforcer = policy._get_enforcer()
        scope = enforcer['no_default']
        user = utils.get_user()
        credentials = policy._user_to_credentials(user)
        target = {
            'project_id': user.project_id,
            'tenant_id': user.project_id,
            'user_id': user.id,
            'domain_id': user.user_domain_id,
            'user.domain_id': user.user_domain_id,
            'group.domain_id': user.user_domain_id,
            'project.domain_id': user.user_domain_id,
        }
        is_valid = policy._check_credentials(scope, 'action', target,
                                             credentials)
        self.assertTrue(is_valid)

    def test_check_credentials_default(self):
        policy.reset()
        enforcer = policy._get_enforcer()
        scope = enforcer['with_default']
        user = utils.get_user()
        credentials = policy._user_to_credentials(user)
        target = {
            'project_id': user.project_id,
            'tenant_id': user.project_id,
            'user_id': user.id,
            'domain_id': user.user_domain_id,
            'user.domain_id': user.user_domain_id,
            'group.domain_id': user.user_domain_id,
            'project.domain_id': user.user_domain_id,
        }
        is_valid = policy._check_credentials(scope, 'action', target,
                                             credentials)
        self.assertFalse(is_valid)


class _PolicyScopedSessionTest(PolicyTestCase):
    """Shared setup for sessions with and without a domain scoped token.

    The request user is scoped to a project and holds ``_roles`` there;
    ``_domain_role`` is the role assigned on the domain, which only the
    domain scoped token in the session carries. That is the domain manager
    persona: its reader and manager roles live on the domain, not on the
    project.
    """

    _roles = [{'id': '1', 'name': 'member'}]
    _domain_role = 'admin'

    def setUp(self):
        # Never inherit the enforcer another test case left behind: the
        # checks below must run against this module's policy files.
        policy.reset()
        self.domain_id = uuid.uuid4().hex
        mock_user = user.User(id=1, roles=self._roles,
                              project_id='project_id',
                              project_name='project',
                              user_domain_id=self.domain_id)
        patcher = mock.patch('openstack_auth.utils.get_user',
                             return_value=mock_user)
        self.MockClass = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(policy.reset)
        self.request = http.HttpRequest()
        self.request.session = {}

    def _use_domain_token(self, role_name=None):
        self.request.session['domain_token'] = _domain_scoped_access_info(
            self.domain_id, role_name or self._domain_role)

    def _use_token_scope(self, project_id):
        self.MockClass.return_value.token = mock.Mock(
            domain={'id': self.domain_id},
            project={'id': project_id})

    def _check_admin_required(self):
        # _KEYSTONE_USE_DOMAIN_SCOPE is computed from the two Keystone
        # settings when the module is imported, so patch it directly.
        with mock.patch.object(policy, '_KEYSTONE_USE_DOMAIN_SCOPE', True):
            return policy.check((("identity", "admin_required"),),
                                request=self.request)


class PolicyTestDomainScopedSession(_PolicyScopedSessionTest):
    """A session holding a domain scoped token.

    The domain scoped token satisfies roles the project scoped token does
    not, so a rule must be accepted on the strength of the domain token
    alone instead of being checked against both scopes.
    """

    def test_check_accepts_domain_scoped_token(self):
        self._use_domain_token()
        self.assertTrue(self._check_admin_required())

    def test_check_can_ignore_the_domain_scoped_token(self):
        """allow_domain_scope=False answers for the project token alone.

        admin_required is role:admin, which this session satisfies only
        through its domain token. A caller that must tell a cloud admin
        apart from a domain admin, such as domain_list() choosing which
        token to send, asks for the project scoped answer.
        """
        self._use_domain_token()
        self.assertTrue(self._check_admin_required())
        with mock.patch.object(policy, '_KEYSTONE_USE_DOMAIN_SCOPE', True):
            self.assertFalse(policy.check(
                (("identity", "admin_required"),), request=self.request,
                allow_domain_scope=False))

    def test_project_credentials_do_not_satisfy_the_rule(self):
        """Pin the premise: only the domain token meets this rule."""
        enforcer = policy._get_enforcer()['identity']
        credentials = policy._user_to_credentials(utils.get_user())
        self.assertFalse(policy._check_credentials(
            enforcer, 'admin_required', {}, credentials))

    def test_domain_target_keys_populated(self):
        self._use_domain_token()
        target = _checked_target(self.request)
        self.assertTrue(target, 'the identity policy check was not run')
        for key in _DOMAIN_TARGET_KEYS:
            self.assertEqual(self.domain_id, target.get(key), key)
        # The project ownership keys are not affected by the domain scope.
        self.assertEqual('project_id', target.get('project_id'))

    def test_domain_token_used_without_prefer_domain_token(self):
        """A domain-only session authorizes with its domain token.

        OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN defaults to False, but this
        session cannot have a project scoped token: its roles are assigned
        on the domain only. The domain credentials must still be used.
        """
        self._use_domain_token(role_name='manager')
        self._use_token_scope(None)
        seen = []

        def record(enforcer_scope, action, target, credentials):
            seen.append(credentials)
            return bool(credentials.get('domain_id'))

        with mock.patch.object(policy, '_KEYSTONE_USE_DOMAIN_SCOPE', False), \
                mock.patch.object(policy, '_check_credentials',
                                  autospec=True, side_effect=record):
            self.assertTrue(policy.check(
                (("identity", "identity:list_users"),), request=self.request))
        self.assertEqual(self.domain_id, seen[0].get('domain_id'))

    def test_domain_credentials_without_service_catalog(self):
        """A domain token without a catalog still yields credentials.

        A domain scoped token is not guaranteed to carry a service catalog.
        Converting it into a user object needs one only to choose a region,
        so the policy attributes must be read from the token itself.
        """

        class _Token(object):
            domain_id = self.domain_id
            user_id = 'user-id'
            username = 'domain-manager'
            roles = [{'name': 'manager'}, {'name': 'reader'}]

        class _User(object):
            pass

        self.request.session['domain_token'] = _Token()
        credentials = policy._domain_to_credentials(
            self.request, _User())
        self.assertEqual(self.domain_id, credentials['domain_id'])
        self.assertEqual(['manager', 'reader'], credentials['roles'])
        self.assertEqual({'id': self.domain_id},
                         credentials['token']['domain'])


class PolicyTestProjectScopedSession(_PolicyScopedSessionTest):
    """The same session without a domain scoped token."""

    def test_domain_target_keys_not_populated(self):
        """The prefixed keys appear only with a domain scoped token.

        A project member implies reader, so populating them here would let
        it satisfy identity:list_users' domain clause and be routed into
        the admin client path, losing its self service users view.
        """
        target = _checked_target(self.request)
        self.assertTrue(target, 'the identity policy check was not run')
        for key in _DOMAIN_TARGET_KEYS:
            self.assertNotIn(key, target)

    def test_project_target_keys_populated(self):
        target = _checked_target(self.request)
        self.assertTrue(target, 'the identity policy check was not run')
        self.assertEqual('project_id', target.get('project_id'))
        self.assertEqual('project_id', target.get('tenant_id'))

    def test_domain_credentials_ignored_for_project_token(self):
        """A project scoped session keeps project scoped authorization."""
        self._use_domain_token(role_name='admin')
        self._use_token_scope('project_id')
        seen = []

        def record(enforcer_scope, action, target, credentials):
            seen.append(credentials)
            return True

        with mock.patch.object(policy, '_KEYSTONE_USE_DOMAIN_SCOPE', False), \
                mock.patch.object(policy, '_check_credentials',
                                  autospec=True, side_effect=record):
            self.assertTrue(policy.check(
                (("identity", "identity:list_users"),), request=self.request))
        self.assertTrue(seen)
        self.assertTrue(all(c.get('domain_id') is None for c in seen))


class PolicyTestDomainScopedFallback(_PolicyScopedSessionTest):
    """A domain token that does not satisfy the rule falls back."""

    _roles = [{'id': '1', 'name': 'admin'}]
    _domain_role = 'member'

    def test_check_falls_back_to_project_credentials(self):
        """The project scoped credentials remain the fallback."""
        self._use_domain_token()
        self.assertTrue(self._check_admin_required())


@test.override_settings(POLICY_FILES={'identity': 'keystone_policy.json'})
class PolicyReloadTestCase(PolicyTestCase):
    _roles = [{'id': '1', 'name': 'admin'}]

    def setUp(self):
        super().setUp()
        policy_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, policy_dir)
        self.policy_file = os.path.join(policy_dir, 'keystone_policy.json')
        self._write_policy('role:admin', mtime=1000)

        patcher = mock.patch.object(policy, '_BASE_PATH', policy_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(policy, 'time')
        self.mock_time = patcher.start()
        self.addCleanup(patcher.stop)
        self.mock_time.monotonic.return_value = 100.0

        policy.reset()
        self.addCleanup(policy.reset)

    def _write_policy(self, check_str, mtime):
        with open(self.policy_file, 'w', encoding='utf-8') as f:
            json.dump({'admin_required': check_str}, f)
        os.utime(self.policy_file, (mtime, mtime))

    def _check_admin_required(self):
        return policy.check((("identity", "admin_required"),),
                            request=self.request)

    def test_policy_file_change(self):
        self.assertTrue(self._check_admin_required())

        self._write_policy('!', mtime=2000)
        self.mock_time.monotonic.return_value += 0.5
        self.assertTrue(self._check_admin_required())

        self.mock_time.monotonic.return_value += 0.5
        self.assertFalse(self._check_admin_required())

    def test_load_rules_interval(self):
        enforcer = policy._get_enforcer()['identity']
        with mock.patch.object(policy.policy.Enforcer,
                               'load_rules') as mock_load_rules:
            for _ in range(10):
                self.assertTrue(self._check_admin_required())
            mock_load_rules.assert_not_called()

            self.mock_time.monotonic.return_value += 1
            for _ in range(10):
                self.assertTrue(self._check_admin_required())
            mock_load_rules.assert_called_once_with(force_reload=False)

            enforcer.load_rules(force_reload=True)
            mock_load_rules.assert_called_with(force_reload=True)
            self.assertEqual(2, mock_load_rules.call_count)


class PolicyTestCaseAdmin(PolicyTestCase):
    _roles = [{'id': '1', 'name': 'admin'}]

    def test_check_admin_required_true(self):
        policy.reset()
        value = policy.check((("identity", "admin_required"),),
                             request=self.request)
        self.assertTrue(value)

    def test_check_identity_rule_not_found_true(self):
        policy.reset()
        value = policy.check((("identity", "i_dont_exist"),),
                             request=self.request)
        # this should succeed because the default check for
        # identity is admin_required
        self.assertTrue(value)

    def test_compound_check_true(self):
        policy.reset()
        value = policy.check((("identity", "admin_required"),
                              ("identity", "identity:default"),),
                             request=self.request)
        self.assertTrue(value)

    def test_check_nova_context_is_admin_true(self):
        policy.reset()
        value = policy.check((("compute", "context_is_admin"),),
                             request=self.request)
        self.assertTrue(value)


@test.override_settings(
    POLICY_FILES={
        'identity': 'policy.v3cloudsample.json',
        'compute': 'nova_policy.json',
    }
)
class PolicyTestCaseV3Admin(PolicyTestCase):
    _roles = [{'id': '1', 'name': 'admin'}]

    def setUp(self):
        mock_user = user.User(id=1, roles=self._roles,
                              user_domain_id='admin_domain_id')
        patcher = mock.patch('openstack_auth.utils.get_user',
                             return_value=mock_user)
        self.MockClass = patcher.start()
        self.addCleanup(patcher.stop)
        self.request = http.HttpRequest()

    @skip("New oslo.policy enforced scope changes.")
    def test_check_cloud_admin_required_true(self):
        policy.reset()
        value = policy.check((("identity", "cloud_admin"),),
                             request=self.request)
        self.assertTrue(value)

    @skip("New oslo.policy enforced scope changes.")
    def test_check_domain_admin_required_true(self):
        policy.reset()
        value = policy.check((
            ("identity", "admin_and_matching_domain_id"),),
            request=self.request)
        self.assertTrue(value)

    def test_check_any_admin_required_true(self):
        policy.reset()
        value = policy.check((("identity", "admin_or_cloud_admin"),),
                             request=self.request)
        self.assertTrue(value)
