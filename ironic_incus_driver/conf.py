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

from ironic.common.i18n import _
from ironic.conf import CONF
from oslo_config import cfg

# Ironic looks for verify_ca in the group that is named like the driver of the
# node, and fails if there is no such group
CONF.register_opts([
    cfg.StrOpt('verify_ca',
               help=_('The default CA bundle or directory to verify the '
                      'certificate of sushy-tools when redfish_verify_ca is '
                      'missing in driver_info or set to True.')),
], group='incus')
