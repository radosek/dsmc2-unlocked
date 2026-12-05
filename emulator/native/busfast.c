/*
 * DSMC2 Virtual Brain — native acceleration shim.
 *
 * Holds the Unicorn callbacks that the CPython side cannot afford to run once per
 * instruction / per idle-loop iteration. Every Unicorn entry point is a function
 * pointer handed in by Python (from the already-loaded libunicorn), so this file has
 * no headers beyond the C standard library, no link-time dependencies, and builds
 * with a bare `cc -O2 -shared -fPIC busfast.c`. If it cannot be built or loaded, the
 * emulator installs the pure-Python hooks instead (emulator/core/native.py).
 *
 * Accelerated today:
 *   - the ThreadX scheduler idle-wake hook (camera._install_idle_wake_hook). It runs
 *     once per idle-loop iteration (every ~3 instructions) for the whole time the
 *     RTOS has no ready thread — most of a boot. In Python that is ~900 ns per
 *     iteration (3.3 MIPS); here it is ~100 ns (~25 MIPS).
 *
 * The hook body is a line-for-line port of the Python one: the pending-IRQ boolean
 * and the IRQ vector are mirrored from OmapIntc / ArmCpu, the IRQ-mask check and the
 * fast-idle exec_ptr probe are the same. Each installed hook owns its own state and
 * is returned to Python as an opaque handle, so any number of cameras/engines can
 * coexist (the test suite creates one per test).
 */

#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>

typedef void *ucp;
typedef unsigned long long u64;

typedef int (*fn_hook_add)(ucp uc, u64 *hh, int type, void *cb, void *ud,
                           u64 begin, u64 end, ...);
typedef int (*fn_hook_del)(ucp uc, u64 hh);
typedef int (*fn_reg_read)(ucp uc, int regid, void *value);
typedef int (*fn_reg_write)(ucp uc, int regid, const void *value);
typedef int (*fn_mem_read)(ucp uc, u64 addr, void *buf, size_t size);
typedef int (*fn_emu_stop)(ucp uc);

enum { UC_HOOK_CODE = 4 };   /* unicorn.h: UC_HOOK_INSN=1, INTR=2, CODE=4 */

typedef struct bf_hook {
    struct bf_hook *next;
    ucp  uc;
    u64  hook;
    u64  exec_ptr_addr;
    u64  irq_vector;
    int  fast_idle;
    int  irq_pending;
    u64  hits;
} bf_hook;

typedef struct {
    fn_hook_add  hook_add;
    fn_hook_del  hook_del;
    fn_reg_read  reg_read;
    fn_reg_write reg_write;
    fn_mem_read  mem_read;
    fn_emu_stop  emu_stop;
    int reg_pc, reg_lr, reg_cpsr, reg_spsr;
    unsigned mode_irq;
    int ready;
    bf_hook *hooks;
} bf_state;

static bf_state S;

/* ------------------------------------------------------------------ init ---- */

int bf_init(void *hook_add, void *hook_del, void *reg_read, void *reg_write,
            void *mem_read, void *emu_stop,
            int reg_pc, int reg_lr, int reg_cpsr, int reg_spsr, unsigned mode_irq)
{
    if (hook_add == 0 || hook_del == 0 || reg_read == 0 || reg_write == 0 ||
        mem_read == 0 || emu_stop == 0)
        return 0;
    S.hook_add  = (fn_hook_add) hook_add;
    S.hook_del  = (fn_hook_del) hook_del;
    S.reg_read  = (fn_reg_read) reg_read;
    S.reg_write = (fn_reg_write) reg_write;
    S.mem_read  = (fn_mem_read) mem_read;
    S.emu_stop  = (fn_emu_stop) emu_stop;
    S.reg_pc = reg_pc; S.reg_lr = reg_lr;
    S.reg_cpsr = reg_cpsr; S.reg_spsr = reg_spsr;
    S.mode_irq = mode_irq;
    S.ready = 1;
    return 1;
}

/* ------------------------------------------------------------ idle wake ---- */

static void inject_irq(ucp uc, bf_hook *h)
{
    uint32_t cpsr = 0, pc = 0, mode, lr, vec;
    S.reg_read(uc, S.reg_cpsr, &cpsr);
    if (cpsr & 0x80)                 /* IRQs masked: inject_irq() is a no-op */
        return;
    S.reg_read(uc, S.reg_pc, &pc);
    mode = (uint32_t) (S.mode_irq | 0x80);
    S.reg_write(uc, S.reg_cpsr, &mode);
    S.reg_write(uc, S.reg_spsr, &cpsr);
    lr = pc + 4;
    S.reg_write(uc, S.reg_lr, &lr);
    vec = (uint32_t) h->irq_vector;
    S.reg_write(uc, S.reg_pc, &vec);
}

static void idle_wake(ucp uc, u64 address, uint32_t size, void *ud)
{
    (void) address; (void) size;
    bf_hook *h = (bf_hook *) ud;
    if (!h) return;
    h->hits++;

    if (!h->irq_pending) {
        if (h->fast_idle) {
            uint32_t exec_ptr = 1;
            if (S.mem_read(uc, h->exec_ptr_addr, &exec_ptr, 4) != 0)
                exec_ptr = 1;
            if (exec_ptr == 0)
                S.emu_stop(uc);
        }
        return;
    }

    /* Pending IRQ: deliver in place only when a thread is actually runnable. */
    uint32_t exec_ptr = 0;
    if (S.mem_read(uc, h->exec_ptr_addr, &exec_ptr, 4) != 0)
        exec_ptr = 0;
    if (exec_ptr == 0)
        inject_irq(uc, h);
}

void *bf_install_idle(void *uc, u64 idle_addr, u64 exec_ptr_addr, u64 irq_vector, int fast_idle)
{
    if (!S.ready) return 0;
    bf_hook *h = (bf_hook *) calloc(1, sizeof(bf_hook));
    if (!h) return 0;
    h->uc = (ucp) uc;
    h->exec_ptr_addr = exec_ptr_addr;
    h->irq_vector = irq_vector;
    h->fast_idle = fast_idle ? 1 : 0;
    u64 hh = 0;
    if (S.hook_add(h->uc, &hh, UC_HOOK_CODE, (void *) idle_wake, h, idle_addr, idle_addr) != 0) {
        free(h);
        return 0;
    }
    h->hook = hh;
    h->next = S.hooks;
    S.hooks = h;
    return (void *) h;
}

void bf_idle_config(void *handle, u64 exec_ptr_addr, u64 irq_vector, int fast_idle)
{
    bf_hook *h = (bf_hook *) handle;
    if (!h) return;
    h->exec_ptr_addr = exec_ptr_addr;
    h->irq_vector = irq_vector;
    h->fast_idle = fast_idle ? 1 : 0;
}

void bf_set_irq_pending(void *handle, int pending)
{
    bf_hook *h = (bf_hook *) handle;
    if (h) h->irq_pending = pending ? 1 : 0;
}

u64 bf_idle_hits(void *handle)
{
    bf_hook *h = (bf_hook *) handle;
    return h ? h->hits : 0;
}

int bf_idle_installed(void *handle)
{
    bf_hook *h = (bf_hook *) handle;
    return h != 0;
}

void bf_idle_remove(void *handle)
{
    bf_hook *h = (bf_hook *) handle;
    if (!h) return;
    if (h->hook)
        S.hook_del(h->uc, h->hook);
    for (bf_hook **p = &S.hooks; *p; p = &(*p)->next) {
        if (*p == h) { *p = h->next; break; }
    }
    free(h);
}
