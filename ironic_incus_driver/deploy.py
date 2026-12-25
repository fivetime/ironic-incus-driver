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

import re
from urllib import parse as urlparse

from ironic.common import async_steps
from ironic.common import exception
from ironic.common.i18n import _
from ironic.common import states
from ironic.conductor import periodics
from ironic.conductor import task_manager
from ironic.conductor import utils as manager_utils
from ironic.drivers import base
from ironic.drivers.modules.redfish import utils as redfish_utils
from oslo_log import log as logging
import sushy

from ironic_incus_driver import cloud_init
from ironic_incus_driver import conf  # noqa: F401

LOG = logging.getLogger(__name__)

# How often to ask whether an installation or an erasure is complete, in
# seconds
POLL_INTERVAL = 5

# Where the task of the emulator is kept in driver_internal_info
TASK_KEY = 'incus_task'

PROPERTIES = {
    'image_source': _("HTTP(S) URL of the root file system of an Incus "
                      "image, or of an image that is a single file. "
                      "Required."),
    'image_checksum': _("SHA-256 checksum of image_source. Required, unless "
                        "image_os_hash_algo is sha256 and "
                        "image_os_hash_value is set."),
    'incus_metadata_source': _("HTTP(S) URL of the metadata tarball, for an "
                               "image in two files."),
    'incus_metadata_checksum': _("SHA-256 checksum of "
                                 "incus_metadata_source."),
}


def _file(info, name, checksum):
    url = info.get(name)
    if (not isinstance(url, str)
            or urlparse.urlparse(url).scheme not in ('http', 'https')):
        raise exception.InvalidParameterValue(
            _('instance_info/%s must be an HTTP(S) URL') % name)
    if not re.fullmatch('[0-9a-fA-F]{64}', str(checksum or '')):
        raise exception.InvalidParameterValue(
            _('The SHA-256 checksum of instance_info/%s is missing or '
              'invalid') % name)
    return {'URL': url, 'SHA256': checksum}


def _rebuild_request(node, names=None):
    """Get the body of a rebuild request from a node

    :param names: see cloud_init.network_config
    :raises: MissingParameterValue or InvalidParameterValue
    """
    info = node.instance_info
    if not info.get('image_source'):
        raise exception.MissingParameterValue(
            _('instance_info/image_source is missing'))
    checksum = info.get('image_checksum')
    if info.get('image_os_hash_algo') == 'sha256':
        checksum = info.get('image_os_hash_value') or checksum
    request = {'Image': _file(info, 'image_source', checksum),
               'CloudInit': cloud_init.cloud_init(node, names)}
    if info.get('incus_metadata_source'):
        request['Metadata'] = _file(info, 'incus_metadata_source',
                                    info.get('incus_metadata_checksum'))
    return request


def _validate_system(node):
    # Without it, Redfish would take the first system of the host
    if not node.driver_info.get('redfish_system_id'):
        raise exception.MissingParameterValue(
            _('driver_info/redfish_system_id is missing'))
    redfish_utils.parse_driver_info(node)


def _interface_names(node):
    """Get the names of the network interfaces by MAC address

    The emulator uses the MAC address as the ID if it does not know the name.
    """
    try:
        interfaces = redfish_utils.get_system(
            node).ethernet_interfaces.get_members()
    except sushy.exceptions.SushyError as exc:
        raise exception.RedfishError(error=exc)
    return {nic.mac_address.lower(): nic.identity for nic in interfaces
            if nic.mac_address
            and nic.identity.lower() != nic.mac_address.lower()}


def _start(node, action, body):
    """Start an action of the emulator

    :param action: Rebuild or Erase
    :returns: URI of its task
    :raises: RedfishError
    """
    _validate_system(node)
    system = redfish_utils.get_system(node)
    actions = (system.json.get('Actions') or {}).get('Oem') or {}
    try:
        target = actions['#SushyTools.%s' % action]['target']
    except KeyError:
        raise exception.RedfishError(error=_(
            'the system does not offer the action %s. Set '
            'user.sushy-tools.rebuild=true on the Incus instance to allow '
            'it, and check that sushy-tools is recent enough') % action)
    try:
        response = system._conn.post(target, data=body)
        return urlparse.urlparse(response.headers['Location']).path
    except KeyError:
        raise exception.RedfishError(error=_('the reply has no task'))
    except sushy.exceptions.SushyError as exc:
        raise exception.RedfishError(error=exc)


def _result(node, uri):
    """Get the result of a task of the emulator

    :returns: `None` while it is running, otherwise whether it succeeded and
        an error message
    :raises: RedfishError or RedfishConnectionError if the emulator cannot
        tell now
    """
    system = redfish_utils.get_system(node)
    try:
        task = system._conn.get(uri).json()
    except sushy.exceptions.ResourceNotFoundError:
        return False, _('sushy-tools does not know the task any more, it was '
                        'probably restarted')
    except sushy.exceptions.SushyError as exc:
        raise exception.RedfishError(error=exc)
    if task.get('TaskState') == 'Completed':
        return True, ''
    if task.get('TaskState') == 'Exception':
        messages = [message.get('Message') or ''
                    for message in task.get('Messages') or []]
        return False, '; '.join(messages) or _('no reason given')
    return None


class IncusDeploy(base.DeployInterface):
    """Install and erase an instance by having Incus rebuild it"""

    def get_properties(self):
        return {**redfish_utils.COMMON_PROPERTIES, **PROPERTIES}

    def validate(self, task):
        _validate_system(task.node)
        _rebuild_request(task.node)

    def _run(self, task, action, body):
        """Start an action, for _poll to finish the step"""
        node = task.node
        manager_utils.node_power_action(task, states.POWER_OFF)
        uri = _start(node, action, body)
        LOG.info('%(action)s of node %(node)s started as %(uri)s',
                 {'action': action, 'node': node.uuid, 'uri': uri})
        node.set_driver_internal_info(TASK_KEY, uri)
        async_steps.set_node_flags(node, skip_current_step=True, polling=True)
        return async_steps.get_return_state(node)

    @base.deploy_step(priority=100)
    @task_manager.require_exclusive_lock
    def deploy(self, task):
        """Replace the root disk by an image"""
        _validate_system(task.node)
        return self._run(task, 'Rebuild', _rebuild_request(
            task.node, _interface_names(task.node)))

    @base.deploy_step(priority=50)
    @task_manager.require_exclusive_lock
    def boot_instance(self, task):
        """Start the new system"""
        task.driver.network.configure_tenant_networks(task)
        manager_utils.node_power_action(task, states.POWER_ON)

    @base.clean_step(priority=10, requires_ramdisk=False)
    @task_manager.require_exclusive_lock
    def erase_devices(self, task):
        """Delete the root disk and make an empty one"""
        if task.node.protected:
            raise exception.NodeProtected(node=task.node.uuid)
        return self._run(task, 'Erase', {})

    @task_manager.require_exclusive_lock
    def tear_down(self, task):
        manager_utils.node_power_action(task, states.POWER_OFF)
        task.driver.network.unconfigure_tenant_networks(task)
        return states.DELETED

    def prepare(self, task):
        pass

    def clean_up(self, task):
        pass

    def take_over(self, task):
        # The task is in the database, _poll goes on with it
        pass

    @periodics.node_periodic(
        purpose='checking the rebuild of an Incus instance',
        spacing=POLL_INTERVAL,
        filters={'reserved': False,
                 'provision_state_in': [states.DEPLOYWAIT, states.CLEANWAIT]},
        predicate_extra_fields=['driver_internal_info'],
        predicate=lambda node: node.driver_internal_info.get(TASK_KEY))
    def _poll(self, task, manager, context):
        node = task.node
        uri = node.driver_internal_info.get(TASK_KEY)
        try:
            result = _result(node, uri)
        except exception.IronicException as exc:
            # The timeout for the callback of a ramdisk ends this at last
            LOG.warning('Cannot check %(uri)s of node %(node)s, trying '
                        'again: %(exc)s',
                        {'uri': uri, 'node': node.uuid, 'exc': exc})
            return
        if result is None:
            return

        task.upgrade_lock()
        node = task.node
        # It may have been aborted in the meantime
        if (node.driver_internal_info.get(TASK_KEY) != uri
                or node.provision_state not in (states.DEPLOYWAIT,
                                                states.CLEANWAIT)):
            return
        cleaning = node.provision_state == states.CLEANWAIT
        node.del_driver_internal_info(TASK_KEY)
        node.save()

        success, error = result
        if success:
            if cleaning:
                manager_utils.notify_conductor_resume_clean(task)
            else:
                manager_utils.notify_conductor_resume_deploy(task)
        elif cleaning:
            manager_utils.cleaning_error_handler(
                task, 'Erasing node %s failed: %s' % (node.uuid, error),
                _('Erasing the instance failed: %s') % error)
        else:
            manager_utils.deploying_error_handler(
                task, 'Installing node %s failed: %s' % (node.uuid, error),
                _('Installing the instance failed: %s') % error)
