import unittest
from certify_native_apic import COMMON, certify


def sample(n):
    names=COMMON|{f'NEXUS_SMP_AFFINITY_OK cpus={n}', f'NEXUS_SMP_RDTSC_NONDECREASING cpus={n}'}
    names|={f'cpu{cpu}_{suffix}' for cpu in range(n)
            for suffix in ('guest_block_irq','effective_affinity','ioapic_destination','window_observed')}
    return {'cpus':n,**{name:True for name in names}}


def run(i):
    return {'databaseId':i,'headSha':'a'*40,'status':'completed','conclusion':'success',
            'samples':[sample(1),sample(2),sample(4)]}


class CertificationTest(unittest.TestCase):
    def test_accepts_only_three_independent_passes_and_matching_emulator(self):
        result=certify('a'*40,[run(3),run(2),run(1)],run(9))
        self.assertEqual(result['whp_runs'],[1,2,3]);self.assertTrue(result['verified'])

    def test_fails_closed_on_bad_matrix_or_ci(self):
        runs=[run(3),run(2),run(1)]
        for bad in ('wrong_sha','failed','pending','missing','false','duplicate_cpu','duplicate_run','bad_emulator'):
            with self.subTest(bad=bad):
                r=[run(3),run(2),run(1)];e=run(9)
                if bad=='wrong_sha': r[1]['headSha']='b'*40
                if bad=='failed': r[1]['conclusion']='failure'
                if bad=='pending': r[1]['status']='in_progress'
                if bad=='missing': del r[0]['samples'][2]['cpu3_guest_block_irq']
                if bad=='false': r[0]['samples'][2]['framebuffer_exact']=False
                if bad=='duplicate_cpu': r[0]['samples'][2]=sample(2)
                if bad=='duplicate_run': r[0]['databaseId']=r[1]['databaseId']
                if bad=='bad_emulator': e['conclusion']='failure'
                with self.assertRaises(ValueError): certify('a'*40,r,e)
        with self.assertRaises(ValueError): certify('a'*40,runs[:2],run(9))


if __name__=='__main__': unittest.main()
