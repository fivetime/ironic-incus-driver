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
"""Turn the config drive of Ironic into the cloud-init keys of Incus"""

import ipaddress
import json

from ironic.common import exception
from ironic.common.i18n import _

# A JSON document is a YAML document
HEADER = '#cloud-config\n'


def _interface(network):
    """Address with its prefix length"""
    address = network['ip_address']
    netmask = network.get('netmask')
    if netmask is not None and '/' not in address:
        if ':' in str(netmask):
            netmask = bin(int(ipaddress.IPv6Address(netmask))).count('1')
        address = '%s/%s' % (address, netmask)
    return str(ipaddress.ip_interface(address))


def _routes(network):
    routes = [{'to': _destination(route), 'via': route['gateway']}
              for route in network.get('routes') or []]
    gateway = network.get('gateway')
    if gateway:
        default = '::/0' if ':' in gateway else '0.0.0.0/0'
        if default not in [route['to'] for route in routes]:
            routes.append({'to': default, 'via': gateway})
    return routes


def _destination(route):
    return str(ipaddress.ip_interface(_interface(
        {'ip_address': route['network'],
         'netmask': route.get('netmask')})).network)


def _nameservers(services):
    return [service['address'] for service in services or []
            if service.get('type') == 'dns']


def network_config(network_data, names=None):
    """Convert OpenStack network data to cloud-init network config version 2

    :param names: names of the interfaces in the instance by MAC address. An
        interface without a name is matched by its MAC address, which does not
        work for the virtual Ethernet interface of a container.

    :raises: InvalidParameterValue if it is malformed or uses bonds or VLANs,
             which belong to the devices of the Incus instance
    """
    ethernets = {}
    links = {}
    try:
        shared_dns = _nameservers(network_data.get('services'))
        for link in network_data.get('links') or []:
            if link.get('type') in ('bond', 'vlan'):
                raise ValueError('link type %s is not supported'
                                 % link['type'])
            ethernet = links[link['id']] = {
                'dhcp4': False, 'dhcp6': False, 'accept-ra': False}
            mac = link['ethernet_mac_address'].lower()
            name = (names or {}).get(mac)
            if not name:
                name = link['id']
                ethernet['match'] = {'macaddress': mac}
            if name in ethernets:
                raise ValueError('several links are %s' % name)
            ethernets[name] = ethernet
            if link.get('mtu'):
                ethernet['mtu'] = link['mtu']

        for network in network_data.get('networks') or []:
            ethernet = links[network['link']]
            kind = network['type']
            if kind in ('ipv4', 'ipv6'):
                ethernet.setdefault('addresses', []).append(
                    _interface(network))
            elif kind in ('ipv4_dhcp', 'dhcp4'):
                ethernet['dhcp4'] = True
            elif kind in ('ipv6_dhcp', 'dhcp6', 'ipv6_dhcpv6-stateful'):
                ethernet['dhcp6'] = ethernet['accept-ra'] = True
            elif kind in ('ipv6_slaac', 'ipv6_dhcpv6-stateless'):
                ethernet['accept-ra'] = True
            else:
                raise ValueError('network type %s is not supported' % kind)
            routes = _routes(network)
            if routes:
                ethernet.setdefault('routes', []).extend(routes)
            dns = _nameservers(network.get('services'))
            if dns:
                ethernet.setdefault('nameservers', {}).setdefault(
                    'addresses', []).extend(dns)

        # netplan has no name servers outside of an interface
        for ethernet in ethernets.values():
            if shared_dns and (ethernet.get('addresses')
                               or ethernet['dhcp4'] or ethernet['accept-ra']):
                known = ethernet.setdefault('nameservers', {}).setdefault(
                    'addresses', [])
                known.extend(dns for dns in shared_dns if dns not in known)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise exception.InvalidParameterValue(
            _('Invalid network_data in the config drive: %(name)s: %(exc)s')
            % {'name': type(exc).__name__, 'exc': exc})
    return {'version': 2, 'ethernets': ethernets}


def _public_keys(meta_data):
    keys = meta_data.get('public_keys') or {}
    if isinstance(keys, dict):
        keys = keys.values()
    return [key['data'] if isinstance(key, dict) else key for key in keys]


def cloud_init(node, names=None):
    """Get the CloudInit part of a rebuild request

    :param node: node whose instance_info may have a config drive
    :param names: see network_config
    :raises: InvalidParameterValue if the config drive cannot be used
    """
    configdrive = node.instance_info.get('configdrive') or {}
    if not isinstance(configdrive, dict):
        raise exception.InvalidParameterValue(
            _('The config drive must be given as JSON with meta_data, '
              'user_data and network_data. An ISO image cannot be used.'))
    if configdrive.get('vendor_data'):
        raise exception.InvalidParameterValue(
            _('vendor_data is not supported in the config drive'))

    result = {}
    user_data = configdrive.get('user_data')
    if isinstance(user_data, (dict, list)):
        user_data = HEADER + json.dumps(user_data)
    if user_data:
        result['UserData'] = user_data

    # Goes to the vendor data, where the user data can override it
    meta_data = configdrive.get('meta_data') or {}
    config = {}
    hostname = (meta_data.get('hostname') or meta_data.get('name')
                or node.name)
    if hostname:
        config['hostname'] = hostname.split('.')[0]
        config['fqdn'] = hostname
        config['prefer_fqdn_over_hostname'] = '.' in hostname
    try:
        keys = _public_keys(meta_data)
    except (KeyError, TypeError):
        raise exception.InvalidParameterValue(
            _('Invalid public_keys in the meta_data of the config drive'))
    if keys:
        config['ssh_authorized_keys'] = keys
    if config:
        result['VendorData'] = HEADER + json.dumps(config)

    if configdrive.get('network_data'):
        result['NetworkConfig'] = json.dumps(
            network_config(configdrive['network_data'], names))
    return result
