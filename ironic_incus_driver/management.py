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

from ironic.drivers import base
from ironic.drivers.modules.redfish import management


class IncusManagement(management.RedfishManagement):
    """Redfish management without what needs firmware

    An instance has no boot mode and no secure boot. The emulator answers that
    they are not implemented, which the Redfish client takes for a temporary
    failure and tries again for half a minute, so do not even ask.
    """

    get_supported_boot_modes = (
        base.ManagementInterface.get_supported_boot_modes)
    get_boot_mode = base.ManagementInterface.get_boot_mode
    set_boot_mode = base.ManagementInterface.set_boot_mode
    get_secure_boot_state = base.ManagementInterface.get_secure_boot_state
    set_secure_boot_state = base.ManagementInterface.set_secure_boot_state
