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

from ironic.drivers import generic
from ironic.drivers.modules import noop
from ironic.drivers.modules.redfish import inspect as redfish_inspect
from ironic.drivers.modules.redfish import power as redfish_power

from ironic_incus_driver import boot
from ironic_incus_driver import deploy
from ironic_incus_driver import management


class IncusHardware(generic.GenericHardware):
    """Instance of an Incus server, reached through sushy-tools

    Power and inspection are plain Redfish. There is no firmware
    and no ramdisk, so everything that needs one is left out.
    """

    @property
    def supported_bios_interfaces(self):
        return [noop.NoBIOS]

    @property
    def supported_boot_interfaces(self):
        return [boot.IncusBoot]

    @property
    def supported_console_interfaces(self):
        return [noop.NoConsole]

    @property
    def supported_deploy_interfaces(self):
        return [deploy.IncusDeploy]

    @property
    def supported_firmware_interfaces(self):
        return [noop.NoFirmware]

    @property
    def supported_inspect_interfaces(self):
        return [redfish_inspect.RedfishInspect, noop.NoInspect]

    @property
    def supported_management_interfaces(self):
        return [management.IncusManagement]

    @property
    def supported_power_interfaces(self):
        return [redfish_power.RedfishPower]

    @property
    def supported_raid_interfaces(self):
        return [noop.NoRAID]

    @property
    def supported_rescue_interfaces(self):
        return [noop.NoRescue]

    @property
    def supported_vendor_interfaces(self):
        return [noop.NoVendor]
