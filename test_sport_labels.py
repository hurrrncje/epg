import os
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import sport_labels as sports


def add(root,title,channel='events',start='233000',stop='235900'):
    row = ET.SubElement(root,'programme',channel=channel,start='20261222'+start+' +0000',
                        stop='20261222'+stop+' +0000')
    ET.SubElement(row,'title').text=title
    return row


@patch.dict(os.environ,{'OPENAI_API_KEY':''})
class SportTests(unittest.TestCase):
    def test_photo(self):
        root = ET.Element('tv')
        for teams in ['Sabres @ Penguins','Bruins @ Islanders','Blues @ Lightning',
                      'Canadiens @ Blue Jackets','Devils @ Rangers']:
            add(root,teams+' (Started 12am)')
        preview=add(root,'Upcoming Event: Providence @ Villanova at 11.30pm','dazn','120000','233000')
        live=add(root,'Providence @ Villanova (Started 11.30pm)','dazn')
        add(root,"College Basketball - Big East Men's: Providence at Villanova (FS1)")
        other=add(root,'Providence @ Villanova','dazn','210000','220000')
        for _ in range(2):
            sports.label_events(root,{'events','dazn'},[],{}, {})
        for row in root[:5]:
            self.assertTrue(row.findtext('title').endswith('(Ice Hockey) (Started 12am)'))
        self.assertEqual(preview.findtext('title'),'Upcoming Event: Providence vs Villanova (Basketball) at 11.30pm')
        self.assertEqual(live.findtext('title'),'Providence vs Villanova (Basketball) (Started 11.30pm)')
        self.assertEqual(other.findtext('title'),'Providence @ Villanova')

    def test_metadata_and_exclusions(self):
        root=ET.Element('tv')
        src=ET.Element('tv')
        ET.SubElement(add(src,'A vs B'),'category').text='NFL'
        game=add(root,'A vs B')
        idle=add(root,'No event today')
        club=add(root,'Arsenal vs Chelsea','team')
        conflict=add(root,'C vs D')
        ET.SubElement(conflict,'desc').text='NBA or NFL'
        sports.label_events(root,{'events'},src,{}, {})
        self.assertEqual(game.findtext('title'),'A vs B (American Football)')
        self.assertEqual(idle.findtext('title'),'No event today')
        self.assertEqual(club.findtext('title'),'Arsenal vs Chelsea')
        self.assertEqual(conflict.findtext('title'),'C vs D')

    @patch.dict(os.environ,{'OPENAI_API_KEY':'mock'})
    @patch('sport_labels.classify')
    def test_cache_and_failure(self,api):
        root=ET.Element('tv')
        a=add(root,'Alpha vs Beta')
        b=add(root,'Gamma vs Delta')
        c=add(root,'E vs F')
        cache={}
        api.return_value=['Cricket','Unknown','invalid']
        sports.label_events(root,{'events'},[],{},cache)
        self.assertEqual(a.findtext('title'),'Alpha vs Beta (Cricket)')
        self.assertEqual(b.findtext('title'),'Gamma vs Delta')
        self.assertEqual(c.findtext('title'),'E vs F')
        a.find('title').text='Alpha vs Beta'
        api.side_effect=TimeoutError
        sports.label_events(root,{'events'},[],{},cache)
        self.assertEqual(len(api.call_args.args[0]),1)
        self.assertEqual(a.findtext('title'),'Alpha vs Beta (Cricket)')
