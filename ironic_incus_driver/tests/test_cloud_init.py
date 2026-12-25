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

import json
import types
import unittest

from ironic.common import exception
import yaml

from ironic_incus_driver import cloud_init


def _node(configdrive=None, name='node1.example.org'):
    info = {} if configdrive is None else {'configdrive': configdrive}
    return types.SimpleNamespace(instance_info=info, name=name)


class CloudInitTestCase(unittest.TestCase):

    def test_none(self):
        self.assertEqual({}, cloud_init.cloud_init(_node(name=None)))

    def test_hostname_and_keys(self):
        result = cloud_init.cloud_init(_node({
            'meta_data': {'public_keys': {'a': 'ssh-ed25519 A'}},
            'user_data': '#cloud-config\n{}'}))
        self.assertEqual('#cloud-config\n{}', result['UserData'])
        self.assertTrue(result['VendorData'].startswith('#cloud-config\n'))
        self.assertEqual(
            {'hostname': 'node1', 'fqdn': 'node1.example.org',
             'prefer_fqdn_over_hostname': True,
             'ssh_authorized_keys': ['ssh-ed25519 A']},
            yaml.safe_load(result['VendorData']))

        result = cloud_init.cloud_init(_node({
            'meta_data': {'hostname': 'other', 'public_keys': [
                {'name': 'a', 'data': 'ssh-ed25519 B'}]},
            'user_data': {'packages': ['vim']}}))
        config = yaml.safe_load(result['VendorData'])
        self.assertEqual('other', config['fqdn'])
        self.assertEqual(['ssh-ed25519 B'], config['ssh_authorized_keys'])
        self.assertEqual('#cloud-config\n{"packages": ["vim"]}',
                         result['UserData'])

    def test_refused(self):
        for configdrive in ('H4sIAAAA', {'vendor_data': {'a': 1}},
                            {'meta_data': {'public_keys': 3}},
                            {'meta_data': {'public_keys': [{'name': 'x'}]}}):
            self.assertRaises(exception.InvalidParameterValue,
                              cloud_init.cloud_init, _node(configdrive))

    def test_network(self):
        result = cloud_init.cloud_init(_node({'network_data': {
            'links': [{'id': 'net0', 'type': 'phy', 'mtu': 9000,
                       'ethernet_mac_address': '00:16:3E:00:00:01'},
                      {'id': 'net1', 'type': 'phy',
                       'ethernet_mac_address': '00:16:3e:00:00:02'},
                      {'id': 'net2', 'type': 'phy',
                       'ethernet_mac_address': '00:16:3e:00:00:03'}],
            'networks': [
                {'id': 'a', 'link': 'net0', 'type': 'ipv4',
                 'ip_address': '192.0.2.5', 'netmask': '255.255.255.0',
                 'routes': [{'network': '0.0.0.0', 'netmask': '0.0.0.0',
                             'gateway': '192.0.2.1'},
                            {'network': '198.51.100.0',
                             'netmask': '255.255.255.0',
                             'gateway': '192.0.2.2'}]},
                {'id': 'b', 'link': 'net0', 'type': 'ipv6',
                 'ip_address': '2001:db8::5',
                 'netmask': 'ffff:ffff:ffff:ffff::',
                 'gateway': '2001:db8::1'},
                {'id': 'c', 'link': 'net1', 'type': 'ipv4_dhcp',
                 'services': [{'type': 'dns', 'address': '192.0.2.54'}]}],
            'services': [{'type': 'dns', 'address': '192.0.2.53'}]}}))
        config = json.loads(result['NetworkConfig'])
        self.assertEqual(2, config['version'])
        first, second, third = (config['ethernets'][name]
                                for name in ('net0', 'net1', 'net2'))
        self.assertEqual({
            'match': {'macaddress': '00:16:3e:00:00:01'}, 'mtu': 9000,
            'dhcp4': False, 'dhcp6': False, 'accept-ra': False,
            'addresses': ['192.0.2.5/24', '2001:db8::5/64'],
            'routes': [{'to': '0.0.0.0/0', 'via': '192.0.2.1'},
                       {'to': '198.51.100.0/24', 'via': '192.0.2.2'},
                       {'to': '::/0', 'via': '2001:db8::1'}],
            'nameservers': {'addresses': ['192.0.2.53']}}, first)
        self.assertTrue(second['dhcp4'])
        self.assertEqual(['192.0.2.54', '192.0.2.53'],
                         second['nameservers']['addresses'])
        self.assertNotIn('nameservers', third)

    def test_network_by_name(self):
        links = [{'id': 'net%d' % i, 'type': 'phy',
                  'ethernet_mac_address': '00:16:3E:00:00:0%d' % i}
                 for i in (1, 2)]
        data = {'links': links, 'networks': [
            {'link': 'net1', 'type': 'ipv4_dhcp'}]}
        ethernets = cloud_init.network_config(
            data, {'00:16:3e:00:00:01': 'eth0'})['ethernets']
        self.assertEqual(['eth0', 'net2'], list(ethernets))
        self.assertNotIn('match', ethernets['eth0'])
        self.assertTrue(ethernets['eth0']['dhcp4'])
        self.assertIn('match', ethernets['net2'])
        self.assertRaises(
            exception.InvalidParameterValue, cloud_init.network_config, data,
            {'00:16:3e:00:00:01': 'net2'})

    def test_bad_network(self):
        link = {'id': 'a', 'type': 'phy',
                'ethernet_mac_address': '00:16:3e:00:00:01'}
        for data in ({'links': [{**link, 'type': 'bond'}]},
                     {'links': [{'id': 'a'}]},
                     {'links': [link], 'networks': [
                         {'link': 'b', 'type': 'ipv4_dhcp'}]},
                     {'links': [link], 'networks': [
                         {'link': 'a', 'type': 'ipv4', 'ip_address': 'x'}]},
                     {'links': [link], 'networks': [
                         {'link': 'a', 'type': 'odd'}]},
                     'text'):
            self.assertRaises(exception.InvalidParameterValue,
                              cloud_init.cloud_init,
                              _node({'network_data': data}))
