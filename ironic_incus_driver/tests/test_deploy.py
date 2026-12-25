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

from ironic.common import driver_factory
from ironic.common import exception
from ironic.common import states
from ironic.conductor import steps as conductor_steps
from ironic.conductor import task_manager
from ironic.conductor import utils as manager_utils
from ironic.drivers.modules.redfish import utils as redfish_utils
from ironic.tests.unit.db import base as db_base
from ironic.tests.unit.objects import utils as obj_utils
import sushy

from ironic_incus_driver import deploy

URI = '/redfish/v1/TaskService/Tasks/1'
SHA = 'a' * 64
INFO = {'image_source': 'https://img/root', 'image_checksum': SHA}


class IncusDeployTestCase(db_base.DbTestCase):

    def setUp(self):
        super().setUp()
        self.config(enabled_hardware_types=['incus'],
                    enabled_boot_interfaces=['incus'],
                    enabled_deploy_interfaces=['incus'],
                    enabled_bios_interfaces=['no-bios'],
                    enabled_console_interfaces=['no-console'],
                    enabled_firmware_interfaces=['no-firmware'],
                    enabled_inspect_interfaces=['redfish', 'no-inspect'],
                    enabled_management_interfaces=['incus'],
                    enabled_network_interfaces=['noop'],
                    enabled_power_interfaces=['redfish'],
                    enabled_raid_interfaces=['no-raid'],
                    enabled_rescue_interfaces=['no-rescue'],
                    enabled_storage_interfaces=['noop'],
                    enabled_vendor_interfaces=['no-vendor'])
        for factory in (driver_factory.HardwareTypesFactory,
                        *driver_factory._INTERFACE_LOADERS.values()):
            factory._extension_manager = None
        self.node = obj_utils.create_test_node(
            self.context, driver='incus', network_interface='noop',
            instance_info=INFO, driver_internal_info={},
            driver_info={'redfish_address': 'https://host',
                         'redfish_system_id': '/redfish/v1/Systems/x'})

        self.system = mock.Mock()
        self.system.json = {'Actions': {'Oem': {
            '#SushyTools.%s' % name: {'target': '/do/%s' % name}
            for name in ('Rebuild', 'Erase')}}}
        self.system.ethernet_interfaces.get_members.return_value = [
            mock.Mock(identity='eth0', mac_address='00:16:3E:00:00:01'),
            mock.Mock(identity='00:16:3e:00:00:02',
                      mac_address='00:16:3e:00:00:02')]
        self.system._conn.post.return_value.headers = {
            'Location': 'https://host' + URI}
        for target, name in ((redfish_utils, 'get_system'),
                             (manager_utils, 'node_power_action'),
                             (manager_utils, 'notify_conductor_resume_clean'),
                             (manager_utils, 'notify_conductor_resume_deploy'),
                             (manager_utils, 'cleaning_error_handler'),
                             (manager_utils, 'deploying_error_handler')):
            patcher = mock.patch.object(target, name, autospec=True)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.get_system.return_value = self.system

    def _task(self, shared=False):
        return task_manager.acquire(self.context, self.node.uuid,
                                    shared=shared)

    def _set(self, **values):
        for name, value in values.items():
            setattr(self.node, name, value)
        self.node.save()

    def test_interfaces_and_steps(self):
        with self._task() as task:
            self.assertIsInstance(task.driver.deploy, deploy.IncusDeploy)
            task.driver.deploy.validate(task)
            self.assertEqual(
                ['deploy', 'boot_instance'],
                [step['step'] for step in
                 conductor_steps._get_deployment_steps(
                     task, enabled=True, sort=True)])
            self.assertEqual(
                ['erase_devices'],
                [step['step'] for step in conductor_steps._get_cleaning_steps(
                    task, enabled=True)])

    def test_no_boot_mode(self):
        with self._task() as task:
            for name in ('get_boot_mode', 'get_secure_boot_state'):
                self.assertRaises(exception.UnsupportedDriverExtension,
                                  getattr(task.driver.management, name), task)
        self.get_system.assert_not_called()

    def test_validate_refuses(self):
        for info in ({}, {**INFO, 'image_source': 'glance-id'},
                     {**INFO, 'image_checksum': 'd41d8cd98f00b204e98'},
                     {**INFO, 'incus_metadata_source': 'https://img/meta'},
                     {**INFO, 'configdrive': 'H4sIAAAA'}):
            self._set(instance_info=info)
            with self._task() as task:
                self.assertRaises(exception.InvalidParameterValue,
                                  task.driver.deploy.validate, task)
        # MissingParameterValue is an InvalidParameterValue
        self._set(instance_info=INFO,
                  driver_info={'redfish_address': 'https://host'})
        with self._task() as task:
            self.assertRaises(exception.MissingParameterValue,
                              task.driver.deploy.validate, task)

    def test_deploy(self):
        self._set(deploy_step={'step': 'deploy'}, instance_info={
            'image_source': 'https://img/root', 'image_checksum': 'md5',
            'image_os_hash_algo': 'sha256', 'image_os_hash_value': SHA,
            'incus_metadata_source': 'https://img/meta',
            'incus_metadata_checksum': 'b' * 64,
            'configdrive': {'user_data': '#cloud-config'}})
        with self._task() as task:
            self.assertEqual(states.DEPLOYWAIT,
                             task.driver.deploy.deploy(task))
            self.node_power_action.assert_called_once_with(
                task, states.POWER_OFF)
        self.system._conn.post.assert_called_once_with('/do/Rebuild', data={
            'Image': {'URL': 'https://img/root', 'SHA256': SHA},
            'Metadata': {'URL': 'https://img/meta', 'SHA256': 'b' * 64},
            'CloudInit': {'UserData': '#cloud-config'}})
        self.node.refresh()
        info = self.node.driver_internal_info
        self.assertEqual(URI, info[deploy.TASK_KEY])
        self.assertTrue(info['deployment_polling'])
        self.assertTrue(info['skip_current_deploy_step'])

    def test_interface_names(self):
        self.assertEqual({'00:16:3e:00:00:01': 'eth0'},
                         deploy._interface_names(self.node))

    def test_erase(self):
        self._set(clean_step={'step': 'erase_devices'})
        with self._task() as task:
            self.assertEqual(states.CLEANWAIT,
                             task.driver.deploy.erase_devices(task))
        self.system._conn.post.assert_called_once_with('/do/Erase', data={})

    def test_erase_protected(self):
        self._set(protected=True, clean_step={'step': 'erase_devices'})
        with self._task() as task:
            self.assertRaises(exception.NodeProtected,
                              task.driver.deploy.erase_devices, task)
        self.node_power_action.assert_not_called()
        self.system._conn.post.assert_not_called()

    def test_not_offered_or_refused(self):
        self._set(deploy_step={'step': 'deploy'})
        self.system._conn.post.side_effect = sushy.exceptions.SushyError('no')
        with self._task() as task:
            self.assertRaisesRegex(exception.RedfishError, 'no',
                                   task.driver.deploy.deploy, task)
            self.system.json = {'Actions': {}}
            self.assertRaisesRegex(exception.RedfishError,
                                   'user.sushy-tools.rebuild',
                                   task.driver.deploy.deploy, task)

    def _poll(self, state, reply):
        self._set(provision_state=state,
                  driver_internal_info={deploy.TASK_KEY: URI})
        if isinstance(reply, Exception):
            self.system._conn.get.side_effect = reply
        else:
            self.system._conn.get.return_value.json.return_value = reply
        manager = mock.Mock()
        manager.iter_nodes.return_value = [
            (self.node.uuid, 'incus', '', self.node.driver_internal_info)]
        with self._task(shared=True) as task:
            interface = task.driver.deploy
        interface._poll(manager, self.context)
        self.node.refresh()
        return self.node.driver_internal_info.get(deploy.TASK_KEY)

    def test_poll_running_or_unreachable(self):
        for reply in ({'TaskState': 'Running'},
                      sushy.exceptions.SushyError('gone for now')):
            self.assertEqual(URI, self._poll(states.DEPLOYWAIT, reply))
        self.notify_conductor_resume_deploy.assert_not_called()
        self.deploying_error_handler.assert_not_called()

    def test_poll_completed(self):
        self.assertIsNone(
            self._poll(states.DEPLOYWAIT, {'TaskState': 'Completed'}))
        self.notify_conductor_resume_deploy.assert_called_once()
        self.assertIsNone(
            self._poll(states.CLEANWAIT, {'TaskState': 'Completed'}))
        self.notify_conductor_resume_clean.assert_called_once()

    def test_poll_failed(self):
        failed = {'TaskState': 'Exception',
                  'Messages': [{'Message': 'disk full'}]}
        self.assertIsNone(self._poll(states.DEPLOYWAIT, failed))
        self.assertIn('disk full',
                      self.deploying_error_handler.call_args.args[2])
        self.assertIsNone(self._poll(states.CLEANWAIT, failed))
        self.assertIn('disk full',
                      self.cleaning_error_handler.call_args.args[2])

    def test_poll_task_lost(self):
        self.assertIsNone(self._poll(
            states.DEPLOYWAIT, sushy.exceptions.ResourceNotFoundError(
                'GET', URI, mock.Mock(status_code=404))))
        self.deploying_error_handler.assert_called_once()

    def test_tear_down(self):
        with self._task() as task:
            self.assertEqual(states.DELETED,
                             task.driver.deploy.tear_down(task))
            self.node_power_action.assert_called_once_with(
                task, states.POWER_OFF)
