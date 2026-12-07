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

from django.test.utils import override_settings
from openstack_auth import policy as policy_backend

from openstack_dashboard import policy
from openstack_dashboard.test import helpers as test

_RECORDED = []


def _recording_check(actions, request, target=None, **kwargs):
    _RECORDED.append(kwargs)
    return True


def _legacy_check(actions, request, target=None):
    """A POLICY_CHECK_FUNCTION written before allow_domain_scope existed."""
    return True


class PolicyTestCase(test.TestCase):
    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_policy_check_set(self):
        value = policy.check((("identity", "admin_required"),),
                             request=self.request)
        self.assertFalse(value)

    @override_settings(POLICY_CHECK_FUNCTION=None)
    def test_policy_check_not_set(self):
        value = policy.check((("identity", "admin_required"),),
                             request=self.request)
        self.assertTrue(value)

    @override_settings(POLICY_CHECK_FUNCTION=_recording_check)
    def test_allow_domain_scope_is_forwarded(self):
        del _RECORDED[:]
        policy.check((("identity", "admin_required"),), request=self.request,
                     allow_domain_scope=False)
        self.assertEqual([{'allow_domain_scope': False}], _RECORDED)

    @override_settings(POLICY_CHECK_FUNCTION=_recording_check)
    def test_allow_domain_scope_not_forwarded_by_default(self):
        del _RECORDED[:]
        policy.check((("identity", "admin_required"),), request=self.request)
        self.assertEqual([{}], _RECORDED)

    @override_settings(POLICY_CHECK_FUNCTION=_legacy_check)
    def test_legacy_check_function_keeps_its_signature(self):
        """A custom check function need not take the keyword.

        It knows nothing of the domain scoped token, so its answer is
        already the project scoped one allow_domain_scope=False asks for.
        """
        value = policy.check((("identity", "admin_required"),),
                             request=self.request, allow_domain_scope=False)
        self.assertTrue(value)


class PolicyBackendTestCase(test.TestCase):
    def test_policy_file_load(self):
        policy_backend.reset()
        enforcer = policy_backend._get_enforcer()
        self.assertEqual(2, len(enforcer))
        self.assertIn('identity', enforcer)
        self.assertIn('compute', enforcer)

    def test_policy_reset(self):
        policy_backend._get_enforcer()
        self.assertEqual(2, len(policy_backend._ENFORCER))
        policy_backend.reset()
        self.assertIsNone(policy_backend._ENFORCER)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_check_admin_required_false(self):
        policy_backend.reset()
        value = policy.check((("identity", "admin_required"),),
                             request=self.request)
        self.assertFalse(value)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_check_identity_rule_not_found_false(self):
        policy_backend.reset()
        value = policy.check((("identity", "i_dont_exist"),),
                             request=self.request)
        # this should succeed because the default check does not exist and
        # if the default check does not exist the policy check should succeed.
        self.assertTrue(value)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_check_nova_context_is_admin_false(self):
        policy_backend.reset()
        value = policy.check((("compute", "context_is_admin"),),
                             request=self.request)
        self.assertFalse(value)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_compound_check_false(self):
        policy_backend.reset()
        value = policy.check((("identity", "admin_required"),
                              ("identity", "identity:default"),),
                             request=self.request)
        self.assertFalse(value)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_scope_not_found(self):
        policy_backend.reset()
        value = policy.check((("dummy", "default"),),
                             request=self.request)
        self.assertTrue(value)


class PolicyBackendTestCaseAdmin(test.BaseAdminViewTests):
    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_check_admin_required_true(self):
        policy_backend.reset()
        value = policy.check((("identity", "admin_required"),),
                             request=self.request)
        self.assertTrue(value)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_check_identity_rule_not_found_true(self):
        policy_backend.reset()
        value = policy.check((("identity", "i_dont_exist"),),
                             request=self.request)
        # This assume the identity policy file does not contain the default
        # check. If both a specified rule and the default rule do not exist,
        # the check should succeed.
        self.assertTrue(value)

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_compound_check_true(self):
        policy_backend.reset()

        # Check a single rule works expectly
        self.assertTrue(policy.check((("identity", "admin_required"),),
                                     request=self.request))
        self.assertTrue(policy.check((("identity", "owner"),),
                                     request=self.request,
                                     target={'user_id': 1}))
        self.assertFalse(policy.check((("identity", "owner"),),
                                      request=self.request,
                                      target={'user_id': 2}))

        self.assertTrue(
            policy.check((("identity", "admin_required"),
                          ("identity", "owner"),),
                         request=self.request, target={'user_id': 1}))
        self.assertFalse(
            policy.check((("identity", "admin_required"),
                          ("identity", "owner"),),
                         request=self.request, target={'user_id': 2}))

    @override_settings(POLICY_CHECK_FUNCTION='openstack_auth.policy.check')
    def test_check_nova_context_is_admin_true(self):
        policy_backend.reset()
        value = policy.check((("compute", "context_is_admin"),),
                             request=self.request)
        self.assertTrue(value)
