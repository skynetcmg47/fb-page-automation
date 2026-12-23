import unittest

from video_processor.verification import compare_packets


class AudioTrimTests(unittest.TestCase):
    def test_changed_sample_trimming_fails_packet_audit(self):
        packet = {'data_hash': 'SHA256:test', 'pts_time': '0', 'dts_time': '0', 'duration_time': '0.02',
                  'side_data_list': [{'side_data_type': 'Skip Samples', 'discard_padding': 956}]}
        changed = {**packet, 'side_data_list': [{'side_data_type': 'Skip Samples', 'discard_padding': 30}]}
        probe = {'streams': [{'index': 0, 'codec_type': 'audio', 'time_base': '1/44100'}]}
        result = compare_packets({0: [packet]}, {0: [changed]}, probe, probe, [0])
        self.assertFalse(result['ok'])
        self.assertIn('audio sample trimming changed', result['failures'][0])
