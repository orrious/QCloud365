"""Capacity validation. Native admission and rollback use the disposable PostGIS cluster."""
import os
import unittest
from unittest.mock import patch
from native_client import unit


class CapacityTest(unittest.TestCase):
    def test_invalid_size_rejected(self):
        for size in ('0','257','invalid','-1'):
            with patch.dict(os.environ,ONEQGIS_POOL_SIZE=size), self.assertRaises(ValueError):
                unit('route',method='GET',path='/ready')

    def test_valid_size(self):
        for size in ('1','256'):
            with patch.dict(os.environ,ONEQGIS_POOL_SIZE=size):
                self.assertEqual(unit('route',method='GET',path='/ready')['endpoint'],'ready')
