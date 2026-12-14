from pathlib import Path
import tempfile
import unittest

from tape.campaign import Campaign
from tape.play import START, play


class CampaignTests(unittest.TestCase):
    def test_history(self):
        game = Campaign()
        game.record(START, [])
        for action in ('promise', 'take key', 'go well', 'unlock', 'go vault',
                       'take bell', 'ring', 'drink', 'drink'):
            play(game, action, action)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'game.cart'
            game.save(path)
            loaded = Campaign.load(path)
        self.assertEqual(game.rows, loaded.rows)
        self.assertEqual(loaded.recall(2)[0]['inventory']['key'], 1)
        self.assertNotIn('key', loaded.recall(4)[0]['inventory'])
        self.assertIn('oath is broken', loaded.recall(7)[1][0]['outcome'])
        self.assertEqual(loaded.recall(8)[0], loaded.recall(9)[0])
        self.assertIn('Cannot', loaded.recall(9)[1][0]['outcome'])
        loaded.recall(2)[0]['inventory'].clear()
        self.assertEqual(game.rows, loaded.rows)

    def test_sparse_and_nested(self):
        game = Campaign()
        for i in range(1030):
            state = {str(j): i % (j+2) for j in range(23)}
            if i % 2:
                state['variable'] = None
            game.record(state, [{'text': '🗝️ 守门人', 'index': i}])
        data = game.encode()
        self.assertEqual(Campaign.decode(data).rows, game.rows)
        with self.assertRaises(ValueError):
            Campaign.decode(data[:-1])

    def test_constant(self):
        game = Campaign()
        game.record({}, [])
        self.assertEqual(Campaign.decode(game.encode()).rows, game.rows)
