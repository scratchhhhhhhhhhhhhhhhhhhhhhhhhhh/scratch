"""Host-only negative tests for the masked PIC/AP IRQ evidence gate."""
import unittest
from native_apic_live_devices_checkpoint import irq_route_checks


class IrqEvidenceTest(unittest.TestCase):
    def sample(self):
        serial='NEXUS_PIC_MASKED master=ff slave=ff cpus=2\n'
        log=''
        for cpu in range(2):
            serial+=f'NEXUS_IRQ_AFFINITY_EFFECTIVE irq=5 cpu={cpu}\n'
            serial+=f'NEXUS_CPU_BLOCK_IRQ_OK irq=5 cpu={cpu} before=10 after=12 pic=ffff\n'
            # CPU 0 physical destination; CPU 1 flat logical destination.
            route=0x40 if cpu==0 else (2<<56)|0x800|0x41
            log+=f'NATIVE_MASKED_PIC_BLOCK_ROUTE cpu={cpu} gsi=5 route=0x{route:x} lapic_id={cpu} ldr={1<<cpu} svr=0x1ff master=ff slave=ff\n'
            log+=f'NATIVE_BLOCK_IRQ_WINDOW cpu={cpu} vector=0x40 flags=0x202 shadow=0x0 pending=0x0 exception=0x0 notification=0x0 halted=false\n'
        return serial,'NATIVE_APIC_BLOCK_MASKED_PIC_TARGETS counts=3,4\n',log

    def test_valid_physical_and_flat_logical_targets(self):
        self.assertTrue(all(irq_route_checks(2,*self.sample()).values()))

    def test_missing_or_wrong_target_and_inactive_pic_fail(self):
        text,out,err=self.sample()
        self.assertFalse(irq_route_checks(2,text,out.replace('3,4','3,0'),err)['all_target_queues_masked_pic'])
        self.assertFalse(irq_route_checks(2,text.replace('pic=ffff','pic=fffe',1),out,err)['cpu0_guest_block_irq'])
        self.assertFalse(irq_route_checks(2,text,out,err.replace('lapic_id=1','lapic_id=2'))['cpu1_ioapic_destination'])
        self.assertFalse(irq_route_checks(2,text,out,err.replace('ldr=2','ldr=4'))['cpu1_ioapic_destination'])
        self.assertFalse(irq_route_checks(2,text,out,err.replace('svr=0x1ff','svr=0xff',1))['cpu0_ioapic_destination'])
        self.assertFalse(irq_route_checks(2,text.replace('after=12','after=11',1),out,err)['cpu0_guest_block_irq'])
        self.assertFalse(irq_route_checks(2,text.replace('cpu=1\n','cpu=0\n'),out,err)['cpu1_effective_affinity'])


if __name__=='__main__':
    unittest.main()
