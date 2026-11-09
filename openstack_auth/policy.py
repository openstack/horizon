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

"""Policy engine for openstack_auth"""

import logging
import os.path
import time

from django.conf import settings
from oslo_config import cfg
from oslo_policy import opts as policy_opts
from oslo_policy import policy
import yaml

from openstack_auth import utils as auth_utils

LOG = logging.getLogger(__name__)

_ENFORCER = None
_BASE_PATH = settings.POLICY_FILES_PATH
_KEYSTONE_USE_DOMAIN_SCOPE = (
    settings.OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN and
    settings.OPENSTACK_KEYSTONE_MULTIDOMAIN_SUPPORT
)

# Enforcer.enforce() calls load_rules() on every check, which stats the
# policy file and lists the policy directories. Do that at most once per
# interval for each enforcer.
_LOAD_RULES_INTERVAL = 1  # seconds


class _Enforcer(policy.Enforcer):
    _last_load = None

    def load_rules(self, force_reload=False):
        now = time.monotonic()
        if (force_reload or self._last_load is None or
                now - self._last_load >= _LOAD_RULES_INTERVAL):
            self._last_load = now
            super().load_rules(force_reload=force_reload)


def _get_policy_conf(policy_file, policy_dirs=None):
    conf = cfg.ConfigOpts()
    # Passing [] is required. Otherwise oslo.config looks up sys.argv.
    conf([])
    policy_opts.set_defaults(conf)
    conf.set_default('policy_file', policy_file, 'oslo_policy')
    # Policy Enforcer has been updated to take in a policy directory
    # as a config option. However, the default value in is set to
    # ['policy.d'] which causes the code to break. Set the default
    # value to empty list for now.
    if policy_dirs is None:
        policy_dirs = []
    conf.set_default('policy_dirs', policy_dirs, 'oslo_policy')
    return conf


def _get_policy_file_with_full_path(service):
    policy_files = settings.POLICY_FILES
    policy_file = os.path.join(_BASE_PATH, policy_files[service])
    policy_dirs = settings.POLICY_DIRS.get(service, [])
    policy_dirs = [os.path.join(_BASE_PATH, policy_dir)
                   for policy_dir in policy_dirs]
    return policy_file, policy_dirs


def _convert_to_ruledefault(p):
    deprecated = p.get('deprecated_rule')
    if deprecated:
        deprecated_rule = policy.DeprecatedRule(
            deprecated['name'],
            deprecated['check_str'],
            deprecated_reason=deprecated.get('deprecated_reason'),
            deprecated_since=deprecated.get('deprecated_since'))
    else:
        deprecated_rule = None

    return policy.RuleDefault(
        p['name'], p['check_str'],
        description=p['description'],
        scope_types=p['scope_types'],
        deprecated_rule=deprecated_rule,
        deprecated_for_removal=p.get('deprecated_for_removal', False),
        deprecated_reason=p.get('deprecated_reason'),
        deprecated_since=p.get('deprecated_since'),
    )


def _load_default_rules(service, enforcer):
    policy_files = settings.DEFAULT_POLICY_FILES
    try:
        policy_file = os.path.join(_BASE_PATH, policy_files[service])
    except KeyError:
        LOG.error('Default policy file for %s is not defined. '
                  'Check DEFAULT_POLICY_FILES setting.', service)
        return

    try:
        with open(policy_file, encoding="utf-8") as f:
            policies = yaml.safe_load(f)
    except IOError as e:
        LOG.error('Failed to open the policy file for %(service)s %(path)s: '
                  '%(reason)s',
                  {'service': service, 'path': policy_file, 'reason': e})
        return
    except yaml.YAMLError as e:
        LOG.error('Failed to load the default policies for %(service)s: '
                  '%(reason)s', {'service': service, 'reason': e})
        return

    defaults = [_convert_to_ruledefault(p) for p in policies]
    enforcer.register_defaults(defaults)


def _get_enforcer():
    global _ENFORCER
    if not _ENFORCER:
        _ENFORCER = {}
        policy_files = settings.POLICY_FILES
        for service in policy_files.keys():
            policy_file, policy_dirs = _get_policy_file_with_full_path(service)
            conf = _get_policy_conf(policy_file, policy_dirs)
            enforcer = _Enforcer(conf)
            enforcer.suppress_default_change_warnings = True
            _load_default_rules(service, enforcer)
            try:
                enforcer.load_rules()
            except IOError:
                # Just in case if we have permission denied error which is not
                # handled by oslo.policy now. It will handled in the code like
                # we don't have any policy file: allow action from the Horizon
                # side.
                LOG.warning("Cannot load a policy file '%s' for service '%s' "
                            "due to IOError. One possible reason is "
                            "permission denied.", policy_file, service)
            except ValueError:
                LOG.warning("Cannot load a policy file '%s' for service '%s' "
                            "due to ValueError. The file might be wrongly "
                            "formatted.", policy_file, service)

            # Ensure enforcer.rules is populated.
            if enforcer.rules:
                LOG.debug("adding enforcer for service: %s", service)
                _ENFORCER[service] = enforcer
            else:
                locations = policy_file
                if policy_dirs:
                    locations += ' and files under %s' % policy_dirs
                LOG.warning("No policy rules for service '%s' in %s",
                            service, locations)
    return _ENFORCER


def reset():
    global _ENFORCER
    _ENFORCER = None


def check(actions, request, target=None, allow_domain_scope=True):
    """Check user permission.

    Check if the user has permission to the action according
    to policy setting.

    :param actions: list of scope and action to do policy checks on,
        the composition of which is (scope, action). Multiple actions
        are treated as a logical AND.

        * scope: service type managing the policy for action

        * action: string representing the action to be checked

            this should be colon separated for clarity.
            i.e.

                | compute:create_instance
                | compute:attach_volume
                | volume:attach_volume

        for a policy action that requires a single action, actions
        should look like

            | "(("compute", "compute:create_instance"),)"

        for a multiple action check, actions should look like
            | "(("identity", "identity:list_users"),
            |   ("identity", "identity:list_roles"))"

    :param request: django http request object. If not specified, credentials
                    must be passed.
    :param target: dictionary representing the object of the action
                      for object creation this should be a dictionary
                      representing the location of the object e.g.
                      {'project_id': object.project_id}
    :param allow_domain_scope: whether the domain scoped token in the
                      session may satisfy the rules. Pass False to ask
                      what the project scoped credentials grant on their
                      own, which is the only way to tell a cloud admin
                      from a domain admin: both satisfy admin_required,
                      but only the cloud admin satisfies it without the
                      domain token.
    :returns: boolean if the user has permission or not for the actions.
    """
    if target is None:
        target = {}
    user = auth_utils.get_user(request)

    enforcer = _get_enforcer()
    # (gmann): Keystone's new RBAC default rules reference the target's
    # attributes with a 'target.' prefix (e.g. 'target.user.id'), while
    # the old, deprecated rules reference them without it (e.g. 'user.id').
    # Only the identity enforcer's rules use these attributes, so key off
    # its 'enforce_new_defaults' setting.
    identity_enforcer = enforcer.get('identity')
    enforce_new_defaults = bool(
        identity_enforcer and
        identity_enforcer.conf.oslo_policy.enforce_new_defaults)

    # Several service policy engines default to a project id check for
    # ownership. Since the user is already scoped to a project, if a
    # different project id has not been specified use the currently scoped
    # project's id.
    #
    # The reason is the operator can edit the local copies of the service
    # policy file. If a rule is removed, then the default rule is used. We
    # don't want to block all actions because the operator did not fully
    # understand the implication of editing the policy file. Additionally,
    # the service APIs will correct us if we are too permissive.
    if target.get('project_id') is None:
        target['project_id'] = user.project_id
    # (gmann): Keystone use some of the policy rule as
    # 'target.project.id' so we need to set the project.id
    # attribute also.
    project_id_key = ('target.project.id' if enforce_new_defaults
                      else 'project.id')
    if target.get(project_id_key) is None:
        target[project_id_key] = user.project_id
    if target.get('tenant_id') is None:
        target['tenant_id'] = target['project_id']
    # (gmann): Some service policies (e.g. Glance's add_image) check
    # ownership via '%(owner)s'. Services like Glance default a new
    # resource's owner to the requester's project id when not specified
    # (see glance.api.v2.images: image['owner'] = req.context.project_id),
    # so mirror that default here.
    if target.get('owner') is None:
        target['owner'] = user.project_id
    # same for user_id
    if target.get('user_id') is None:
        target['user_id'] = user.id
    # (gmann): Keystone use some of the policy rule as
    # 'target.user.id' so we need to set the user.id
    # attribute also.
    user_id_key = 'target.user.id' if enforce_new_defaults else 'user.id'
    if target.get(user_id_key) is None:
        target[user_id_key] = user.id

    if enforce_new_defaults:
        domain_id_keys = [
            'domain_id',
        ]
    else:
        domain_id_keys = [
            'domain_id',
            'project.domain_id',
            'user.domain_id',
            'group.domain_id',
        ]
    # populates domain id keys with user's current domain id
    for key in domain_id_keys:
        if target.get(key) is None:
            target[key] = user.user_domain_id

    credentials = _user_to_credentials(user)
    domain_credentials = (_domain_to_credentials(request, user)
                          if allow_domain_scope else None)
    # A user whose only role assignments are on a domain can only log in with
    # a domain scoped token. The project scoped credentials are then empty, so
    # the domain token must be used for the identity policy checks even when
    # OPENSTACK_KEYSTONE_PREFER_DOMAIN_TOKEN is not enabled.
    use_domain_credentials = (
        _KEYSTONE_USE_DOMAIN_SCOPE or _token_is_domain_scoped(user))
    if domain_credentials and domain_credentials.get('domain_id'):
        # Keystone's SRBAC rules reference target attributes with a literal
        # 'target.' prefix and match them against the token's domain_id.
        # Only a domain scoped token carries one: keystone's credentials for
        # a project scoped token have no domain_id, and a plain member
        # implies reader, so populating these keys without a domain token
        # would let the member pass identity:list_users and lose its self
        # service view.
        for key in ['target.domain_id',
                    'target.domain.id',
                    'target.project.domain_id',
                    'target.user.domain_id',
                    'target.group.domain_id']:
            if target.get(key) is None:
                target[key] = user.user_domain_id
        # The SRBAC persona rules check the token's own scope with a dotted
        # kind (token.domain.id); oslo.policy resolves kinds by nested dict
        # traversal, so expose the domain scoped token's domain the same way
        # keystone does in its credentials.
        token_scope = domain_credentials.setdefault('token', {})
        token_scope.setdefault('domain', {})['id'] = \
            domain_credentials['domain_id']

    for action in actions:
        scope, action = action[0], action[1]
        if scope in enforcer:
            # this is for handling the v3 policy file and will only be
            # needed when a domain scoped token is present
            if (scope == 'identity' and domain_credentials and
                    use_domain_credentials):
                # A rule satisfied by the domain scoped token is accepted:
                # the domain token is keystone's authoritative view of the
                # user's domain-wide assignments (e.g. the domain manager
                # persona) and the project scoped token need not repeat
                # them. If it does not satisfy the rule, fall back to the
                # project scoped credentials below.
                if _check_credentials(enforcer[scope],
                                      action,
                                      target,
                                      domain_credentials):
                    continue

            # use project credentials
            if not _check_credentials(enforcer[scope],
                                      action, target, credentials):
                return False

        # if no policy for scope, allow action, underlying API will
        # ultimately block the action if not permitted, treat as though
        # allowed
    return True


def _check_credentials(enforcer_scope, action, target, credentials):
    is_valid = True
    try:
        allowed = enforcer_scope.enforce(
            action,
            target,
            credentials,
            do_raise=True,
        )
    except (policy.PolicyNotAuthorized, policy.InvalidScope):
        allowed = False
    if not allowed:
        # to match service implementations, if a rule is not found,
        # use the default rule for that service policy
        #
        # waiting to make the check because the first call to
        # enforce loads the rules
        if action not in enforcer_scope.rules:
            try:
                allowed = enforcer_scope.enforce(
                    'default',
                    target,
                    credentials,
                    do_raise=True,
                )
            except (policy.PolicyNotAuthorized, policy.InvalidScope):
                allowed = False
            if not allowed:
                if 'default' in enforcer_scope.rules:
                    is_valid = False
        else:
            is_valid = False
    return is_valid


def _user_to_credentials(user):
    if not hasattr(user, "_credentials"):
        roles = [role['name'] for role in user.roles]
        user._credentials = {'user_id': user.id,
                             'username': user.username,
                             'project_id': user.project_id,
                             'tenant_id': user.project_id,
                             'project_name': user.project_name,
                             'is_admin': user.is_superuser,
                             'roles': roles}
    return user._credentials


def _token_is_domain_scoped(user):
    """Return whether the current session token is domain scoped.

    The token scope is what the identity calls use, so it also decides
    whether the domain scoped credentials may authorize a policy check.
    """
    token = getattr(user, 'token', None)
    return bool(getattr(token, 'domain', {}).get('id')) and not getattr(
        token, 'project', {}).get('id')


def _domain_to_credentials(request, user):
    """Build policy credentials from the domain scoped token in the session.

    Converting the stored token into a user object needs a service catalog
    only to choose a region, and a domain scoped token is not guaranteed to
    carry one. Build the policy attributes directly so a catalog-less token
    still authorizes the user's domain-wide roles instead of silently
    falling back to the project scoped credentials.
    """
    if not hasattr(user, "_domain_credentials"):
        session = getattr(request, 'session', None)
        domain_auth_ref = session.get('domain_token') if session else None

        # A real domain token carries a string domain_id. Treat anything else
        # as no domain token so a Mock request/session in tests, or a malformed
        # token, cannot be mistaken for one and iterated for roles.
        domain_id = getattr(domain_auth_ref, 'domain_id', None)
        if (not domain_auth_ref or
                not isinstance(domain_id, str) or not domain_id):
            user._domain_credentials = None
            return None

        role_names = getattr(domain_auth_ref, 'role_names', None)
        if not isinstance(role_names, (list, tuple, set)):
            role_names = []
        role_names = list(role_names)
        if not role_names:
            roles = getattr(domain_auth_ref, 'roles', None)
            if isinstance(roles, (list, tuple, set)):
                role_names = [
                    role['name']
                    for role in roles
                    if isinstance(role, dict) and role.get('name')
                ]
        user._domain_credentials = {
            'user_id': domain_auth_ref.user_id,
            'username': getattr(domain_auth_ref, 'username', None),
            'project_id': None,
            'tenant_id': None,
            'project_name': None,
            'domain_id': domain_id,
            'is_admin': bool(set(role_names) &
                             set(settings.OPENSTACK_KEYSTONE_ADMIN_ROLES)),
            'roles': role_names,
            # SRBAC rules read the token scope as token.domain.id; expose
            # the domain scoped token like keystone does in its credentials.
            'token': {'domain': {'id': domain_id}},
        }
    return user._domain_credentials
