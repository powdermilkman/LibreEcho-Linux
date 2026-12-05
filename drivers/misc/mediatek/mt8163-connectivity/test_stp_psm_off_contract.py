#!/usr/bin/env python3
"""Compiled contract: STP power save is off by default on LibreEcho.

On 2026-12-05 the dev Echo lost Wi-Fi overnight.  The STP PSM idle timer is
only restarted by host TX, so with the Bluetooth proxy streaming LE adverts the
host kept sending the WMT sleep command while the chip was mid-RX.  One
handshake went unanswered (opfunc_pwr_sv: read SLEEP_EVT fail), the whole-chip
reset failed and wlan0 stayed gone until a power cycle.  The Echo is mains
powered, so PSM buys nothing.

wmt_lib_ps_enable/disable/ctrl are compiled from wmt_lib.c against stubs that
record the STP calls.  With the shipped default, every ENABLE_PSM_MONITOR()
(wmt_lib_ps_enable) must leave the STP sleep monitor disabled, and only once;
the wmt_dbg switch must still turn PSM on and off.
"""

from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest


HERE = Path(__file__).resolve().parent
CORE = HERE / "conn_soc/common/core"
WMT_LIB = CORE / "wmt_lib.c"
STP_CORE = CORE / "stp_core.c"
STP_CORE_H = CORE / "include/stp_core.h"


def function(source: str, signature: str) -> str:
    start = source.index(signature)
    depth = 0
    for i in range(source.index("{", start), len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[start:i + 1]
    raise AssertionError(f"unterminated {signature}")


def ps_globals(source: str) -> str:
    block = source[source.index("#if CFG_WMT_PS_SUPPORT\nstatic UINT32 gPsIdleTime"):]
    block = block[:block.index("#endif")]
    keep = [line for line in block.splitlines()
            if re.match(r"static UINT32 gPs(IdleTime|Enable)\b", line)]
    assert len(keep) == 2, keep
    return "\n".join(keep)


HARNESS = textwrap.dedent(
    r"""
    #include <stdio.h>
    typedef int INT32;
    typedef unsigned int UINT32;
    #define VOID void
    #define STP_PSM_IDLE_TIME_SLEEP 5000

    static int monitor_disabled; /* STP comes up with the monitor armed */
    static int enable_calls, disable_calls, last_idle;

    INT32 mtk_wcn_stp_psm_enable(INT32 idle) {
        enable_calls++; last_idle = idle; monitor_disabled = 0; return 0;
    }
    INT32 mtk_wcn_stp_psm_disable(VOID) {
        disable_calls++; monitor_disabled = 1; return 0;
    }
    INT32 mtk_wcn_stp_psm_is_disabled(VOID) { return monitor_disabled; }

    @GLOBALS@
    @FUNCS@

    #define CHECK(e) do { if (!(e)) { printf("FAIL %d: %s\n", __LINE__, #e); return 1; } } while (0)
    int main(void) {
        int i;
        /* Boot and every ENABLE_PSM_MONITOR(): monitor ends disabled, once. */
        for (i = 0; i < 50; i++)
            CHECK(wmt_lib_ps_enable() == 0);
        CHECK(monitor_disabled == 1);
        CHECK(enable_calls == 0);
        CHECK(disable_calls == 1);
        /* DISABLE_PSM_MONITOR() with PSM off stays a no-op that succeeds. */
        CHECK(wmt_lib_ps_disable() == 0);
        CHECK(disable_calls == 1);
        /* A whole-chip reset re-arms STP; the next enable turns it off again. */
        monitor_disabled = 0;
        CHECK(wmt_lib_ps_enable() == 0);
        CHECK(monitor_disabled == 1 && disable_calls == 2);
        /* wmt_dbg "0x0 <ms>" still turns PSM on with the given idle time... */
        wmt_lib_ps_set_idle_time(3000);
        CHECK(wmt_lib_ps_ctrl(1) == 0);
        CHECK(enable_calls == 1 && last_idle == 3000 && monitor_disabled == 0);
        /* ...and "0x0 0x0" off again. */
        CHECK(wmt_lib_ps_ctrl(0) == 0);
        CHECK(monitor_disabled == 1);
        CHECK(wmt_lib_ps_enable() == 0);
        CHECK(enable_calls == 1 && monitor_disabled == 1);
        puts("ok");
        return 0;
    }
    """
)


class StpPsmOffContract(unittest.TestCase):
    def test_psm_off_by_default_compiled(self):
        source = WMT_LIB.read_text(encoding="utf-8")
        funcs = "\n".join(
            function(source, sig) for sig in (
                "INT32 wmt_lib_ps_set_idle_time(UINT32 psIdleTime)",
                "INT32 wmt_lib_ps_enable(VOID)",
                "INT32 wmt_lib_ps_disable(VOID)",
                "INT32 wmt_lib_ps_ctrl(UINT32 state)",
            ))
        # ps_ctrl calls the others before their definitions in the source.
        protos = ("INT32 wmt_lib_ps_enable(VOID);\n"
                  "INT32 wmt_lib_ps_disable(VOID);\n")
        program = HARNESS.replace("@GLOBALS@", ps_globals(source)) \
                         .replace("@FUNCS@", protos + funcs)
        with tempfile.TemporaryDirectory() as tmp:
            c = Path(tmp) / "psm.c"
            exe = Path(tmp) / "psm"
            c.write_text(program, encoding="utf-8")
            subprocess.run(["cc", "-std=gnu99", "-Wall", "-Werror", str(c),
                            "-o", str(exe)], check=True)
            result = subprocess.run([str(exe)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stp_exports_monitor_state(self):
        header = STP_CORE_H.read_text(encoding="utf-8")
        self.assertIn("extern INT32 mtk_wcn_stp_psm_is_disabled(VOID);", header)
        body = function(STP_CORE.read_text(encoding="utf-8"),
                        "INT32 mtk_wcn_stp_psm_is_disabled(VOID)")
        self.assertIn("STP_IS_READY(stp_core_ctx)", body)
        self.assertIn("stp_psm_is_disable(STP_PSM_CORE(stp_core_ctx))", body)


if __name__ == "__main__":
    unittest.main()
