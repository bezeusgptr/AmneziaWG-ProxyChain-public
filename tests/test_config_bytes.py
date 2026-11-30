"""PUBLIC non-ASCII comments must survive manager config/journal boundaries byte-exact."""
import sys,unittest
from pathlib import Path
import test_manager as fixture
from test_manager import K1,K2,K3,OWNER,TEST

class ConfigBytesTests(unittest.TestCase):
 setUp=fixture.ManagerTests.setUp
 tearDown=fixture.ManagerTests.tearDown
 manager=fixture.ManagerTests.manager
 row=fixture.ManagerTests.row
 def comments(self):
  # Original UTF8 comments and opaque non-UTF8 bytes are data, not fields.
  prefix='# PUBLIC комментарий: сохранить побайтно\n'.encode()+b'# PUBLIC opaque\xff\x85\xfe\n'
  self.before=self.before.replace(b'[Interface]\n',b'[Interface]\n'+prefix,1)
  self.conf.write_bytes(self.before)
  return prefix
 def test_exact_broker_form_lifecycle_preserves_original_comment_bytes(self):
  marker=self.comments();ino=self.conf.stat().st_ino
  m=self.manager(issue=lambda:('PUBLIC-PRIVATE-FIXTURE',K3))
  try:
   result=m.mutate('add','sample-profile',{'address':'10.8.0.253/32','platform':'generic','export_profile':'amneziawg','notes':'Temporary console acceptance'})
  except Exception as e:self.fail('PUBLIC byte-comment creation rejected: '+type(e).__name__)
  self.assertIn('PUBLIC-PRIVATE-FIXTURE',result.client_config)
  self.assertEqual(self.rt.peers[K3],'10.8.0.253/32')
  for action in ('disable','enable','remove'):
   m.mutate(action,'sample-profile')
   self.assertIn(marker,self.conf.read_bytes())
   self.assertEqual(self.conf.stat().st_ino,ino)
   self.assertEqual(self.rt.peers[K1],OWNER)
  self.assertIsNone(self.row('sample-profile'))
  self.assertFalse((self.state/'pending.json').exists())
 def test_leading_utf8_comments_preserved_before_interface(self):
  self.before='# PUBLIC начало конфигурации\n\n'.encode()+self.before
  self.conf.write_bytes(self.before)
  try:self.manager().mutate('disable','proof')
  except Exception as e:self.fail('leading comments rejected: '+type(e).__name__)
  self.assertTrue(self.conf.read_bytes().startswith(self.before.split(b'[Peer]')[0]))
 def test_active_fields_before_interface_rejected(self):
  from vpnchain.active import sections,Rejected
  with self.assertRaisesRegex(Rejected,'CONFIG_FORMAT'):
   sections(b'Address = 10.8.0.1/24\n'+self.before)
 def test_known_rollback_preserves_opaque_bytes(self):
  self.comments()
  fixture.ManagerTests.test_write_failure_rolls_back_and_preserves_inode(self)
 def test_startup_recovery_preserves_opaque_journal_snapshot(self):
  self.comments()
  fixture.ManagerTests.test_crash_journal_recovers_without_touching_owner(self)
 def test_partial_write_recovery_preserves_opaque_bytes(self):
  self.comments()
  fixture.ManagerTests.test_partial_write_crash_recovery(self)
 def test_uncertain_commit_recovery_preserves_opaque_bytes(self):
  self.comments()
  fixture.ManagerTests.test_uncertain_commit_keeps_known_after_journal_for_recovery(self)
 def test_foreign_nonascii_comment_drift_stops_without_overwrite(self):
  from vpnchain.active import Rejected
  self.comments();native=self.rt.set_peer
  foreign=self.before+'# PUBLIC чужой комментарий\n'.encode()
  def change(key,address):
   native(key,address);self.conf.write_bytes(foreign)
  self.rt.set_peer=change
  with self.assertRaisesRegex(Rejected,'ROLLBACK_REQUIRES_RECOVERY'):
   self.manager().mutate('disable','proof')
  self.assertEqual(self.conf.read_bytes(),foreign)
  self.assertTrue((self.state/'pending.json').exists())
  self.assertEqual(self.row()['enabled'],1)
 def test_nonascii_protocol_field_key_or_address_stops_before_issuance(self):
  from vpnchain.active import Rejected
  self.comments();issued=[]
  bad=[self.before.replace(b'PublicKey = '+K2.encode(),b'PublicKey = '+bytes([255])+K2.encode()),
       self.before.replace(TEST.encode(),b'10.8.0.'+bytes([255])+b'/32'),
       self.before.replace(b'PublicKey = '+K2.encode(),'PublicКey = '.encode()+K2.encode())]
  m=self.manager(issue=lambda:issued.append(True) or ('PUBLIC-PRIVATE-FIXTURE',K3))
  for raw in bad:
   with self.subTest(case=bad.index(raw)):
    self.conf.write_bytes(raw)
    with self.assertRaises(Rejected):m.mutate('add','sample-profile',{'address':'10.8.0.253/32'})
    self.assertEqual(self.conf.read_bytes(),raw)
    self.assertFalse((self.state/'pending.json').exists())
  self.assertEqual(issued,[]);self.assertEqual(self.rt.calls,[])
if __name__=='__main__':unittest.main()
