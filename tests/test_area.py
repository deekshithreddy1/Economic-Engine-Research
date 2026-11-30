import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import requests
from app import area

class AreaTests(unittest.TestCase):
    def test_unnamed_businesses_are_not_merged(self):
        records=[{'type':'node','id':i,'lat':40,'lon':-74,'tags':{'amenity':'cafe'}} for i in (1,2)]
        self.assertEqual(len(area.normalize_businesses(records,40,-74,1)),2)

    def test_proxy_failure_has_actionable_message(self):
        def failed(*args): raise requests.exceptions.ProxyError('secret proxy address')
        result=area.safe_load(failed)
        self.assertIn('proxy',result['message'])
        self.assertNotIn('secret',json.dumps(result))

    def test_distance_and_radius_filter(self):
        self.assertEqual(area.distance_miles(40,-74,40,-74),0)
        records=[{'type':'node','id':1,'lat':40,'lon':-74,'tags':{'name':'Cafe A','amenity':'cafe'}}, {'type':'way','id':2,'center':{'lat':40,'lon':-74},'tags':{'name':'Cafe A','amenity':'cafe'}}, {'type':'node','id':3,'lat':41,'lon':-74,'tags':{'name':'Far','shop':'supermarket'}}]
        result=area.normalize_businesses(records,40,-74,1)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['category'],'cafe')
        self.assertEqual(result[0]['source_url'],'https://www.openstreetmap.org/node/1')

    def test_failure_not_zero_inventory(self):
        def failed(*args): raise requests.ConnectionError('key=secret')
        result=area.safe_load(failed)
        self.assertEqual(result['status'],'unavailable')
        self.assertNotIn('records',result)
        self.assertNotIn('secret',json.dumps(result))

    def test_partial_overpass_not_presented_as_complete(self):
        with patch.object(area,'remote_json',return_value={'remark':'runtime error','elements':[]}):
            self.assertEqual(area.safe_load(area.businesses,40,-74,1)['status'],'unavailable')

    def test_census_scope_and_suppressed_estimates(self):
        fields=['NAME','B01003_001E','B01003_001M','B11001_001E','B11001_001M','B19013_001E','B19013_001M','B25064_001E','B25064_001M']
        replies=[{'vintages':[{'vintageName':'ACS2024_Current'}]}, {'result':{'geographies':{'Census Tracts':[{'STATE':'36','COUNTY':'047','TRACT':'007700','GEOID':'36047007700'}]}}}, [fields,['Test tract','1000','50','400','30','-666666666','-222222222','2000','100']]]
        with patch.object(area,'remote_json',side_effect=replies): result=area.demographics(40,-74)
        self.assertIsNone(result['values']['median_household_income']['estimate'])
        self.assertEqual(result['values']['median_gross_rent']['estimate'],2000)
        self.assertIn('NOT the selected radius',result['scope'])

    def test_cache_is_scoped_and_no_repeat_download(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{'EIE_DB_PATH':str(Path(d)/'cache.sqlite3')}), patch.object(area,'businesses',return_value={'status':'ok','records':[]}) as businesses, patch.object(area,'demographics',return_value={'status':'ok'}) as demographics:
            first=area.analyze_area(40,-74,1)
            second=area.analyze_area(40,-74,1)
            third=area.analyze_area(40,-74,2)
            nearby_radius=area.analyze_area(40,-74,1.004)
            self.assertFalse(first['cached']);self.assertTrue(second['cached']);self.assertFalse(third['cached'])
            self.assertFalse(nearby_radius['cached'])
            self.assertEqual(businesses.call_count,3);self.assertEqual(demographics.call_count,3)

if __name__=='__main__': unittest.main()
