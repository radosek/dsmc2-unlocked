# bscan_flash_read.tcl - read the LSB config flash through the FPGA's boundary scan (EXTEST).
# For a rev 5 DSMC2 LSB (Kintex-7 XC7K325T-FFG676 + Micron MT28EW256ABA). Needs Xilinx ISE 14.7 and a
# Platform Cable USB II wired to J7 as described in README.md.
# Read cycles only: flash write-enable is driven HIGH the whole time. Nothing is written.
# Run from the "ISE Design Suite 32 Bit Command Prompt":
#   xtclsh bscan_flash_read.tcl id
#   xtclsh bscan_flash_read.tcl read <start_word_hex> <count> <outfile> ?settle_ms? ?freq_hz? ?pre?
#     pre = 1 : also read each word after pre-charging D13 high and low (slow; test only)
# Cell numbers come from xc7k325t_ffg676.bsd (BOUNDARY_LENGTH 1631); balls from the AMD package file.
set BSRLEN 1631
set NIB 408
set CTRL_ALL {0 8 11 44 47 50 53 56 59 62 65 68 71 74 77 80 83 86 89 92 95 98 101 104 107 110 113 116 119 122 125 128 131 134 137 140 143 146 149 152 155 158 161 164 167 170 173 176 179 182 185 188 191 194 197 200 203 206 209 212 215 218 221 224 227 230 233 236 239 242 245 248 251 254 257 260 263 266 269 272 275 278 281 284 287 290 293 296 299 302 305 308 311 314 317 320 323 326 329 332 335 338 341 344 347 350 353 356 359 362 365 368 371 374 377 380 383 386 389 392 395 398 401 404 407 410 413 416 419 422 425 428 431 434 437 440 443 446 449 452 455 458 461 464 467 470 473 476 479 482 485 488 491 571 574 577 580 583 586 589 592 595 598 601 604 607 610 613 616 619 622 625 628 631 634 637 640 643 646 649 652 655 658 661 664 667 670 673 676 679 682 685 688 691 694 697 700 703 706 709 712 715 718 721 724 727 730 733 736 739 742 745 748 751 754 757 760 763 766 769 772 775 778 781 784 787 790 793 796 799 802 805 808 811 814 817 820 823 826 829 832 835 838 841 844 847 850 853 856 859 862 865 868 871 874 877 880 883 886 889 892 895 898 901 904 907 910 913 916 919 922 925 928 931 934 937 940 943 946 949 952 955 958 961 964 967 970 973 976 979 982 985 988 991 994 997 1000 1003 1006 1009 1012 1015 1018 1021 1024 1027 1030 1033 1036 1039 1042 1045 1048 1051 1054 1057 1060 1063 1066 1069 1072 1075 1078 1081 1084 1087 1090 1093 1096 1099 1102 1105 1108 1111 1114 1117 1120 1123 1126 1129 1132 1135 1138 1141 1144 1147 1150 1153 1156 1159 1162 1165 1168 1171 1174 1177 1180 1183 1186 1189 1192 1195 1198 1201 1204 1207 1210 1213 1216 1219 1222 1225 1228 1231 1234 1237 1240 1243 1246 1249 1252 1255 1258 1261 1264 1267 1270 1273 1276 1279 1282 1285 1288 1291 1294 1297 1300 1303 1306 1309 1312 1315 1318}
set A_OUT {875 878 881 884 887 890 893 899 902 905 908 911 914 917 920 923 1037 1040 1043 1049 1052 1055 1058 1061}
set A_CTRL {874 877 880 883 886 889 892 898 901 904 907 910 913 916 919 922 1036 1039 1042 1048 1051 1054 1057 1060}
set D_IN {1017 1014 1011 1008 999 996 993 990 984 981 978 975 972 966 963 960}
set A_IN {876 879 882 885 888 891 894 900 903 906 909 912 915 918 921 924 1038 1041 1044 1050 1053 1056 1059 1062}
set D_OUT {1016 1013 1010 1007 998 995 992 989 983 980 977 974 971 965 962 959}
set D_CTRL {1015 1012 1009 1006 997 994 991 988 982 979 976 973 970 964 961 958}
set PRE_BIT 13
if {[info exists env(BSCAN_PRE_BIT)]} { set PRE_BIT $env(BSCAN_PRE_BIT) }
set D13_OUT [lindex $D_OUT $PRE_BIT]
set D13_CTRL [lindex $D_CTRL $PRE_BIT]
set FCS_OUT 986; set FCS_CTRL 985; set FCS_IN 987
set FOE_OUT 1034; set FOE_CTRL 1033; set FOE_IN 1035
set FWE_OUT 1031; set FWE_CTRL 1030; set FWE_IN 1032
set IR_SAMPLE "01"
set IR_EXTEST "26"
set EXPECT_ID "3651093"

set PORT "USB21"
if {[info exists env(BSCAN_PORT)]} { set PORT $env(BSCAN_PORT) }

if {[info exists env(BSCAN_MOCK)]} {
    source $env(BSCAN_MOCK)
} else {
    if {[info exists env(XIL_CSE_TCL)] && [string length $env(XIL_CSE_TCL)] > 0} {
        source $env(XIL_CSE_TCL)/csejtag.tcl
    } else {
        source $env(XILINX)/cse/tcl/csejtag.tcl
    }
}
namespace import ::chipscope::*

proc writeMessage {handle msgFlags msg} {
    global CSE_MSG_DEBUG CSE_MSG_NOISE
    if {$msgFlags != $CSE_MSG_DEBUG && $msgFlags != $CSE_MSG_NOISE} { puts -nonewline $msg; flush stdout }
}

# ---- bit vectors: a Tcl list of NIB nibbles, element 0 = bits 0..3 (bit 0 is nearest TDO) ----
proc vecNew {} { global NIB; set v {}; for {set i 0} {$i < $NIB} {incr i} { lappend v 0 }; return $v }
proc vecSet {vname cell val} {
    upvar $vname v
    set n [expr {$cell / 4}]; set m [expr {1 << ($cell % 4)}]
    set x [lindex $v $n]
    if {$val} { set x [expr {$x | $m}] } else { set x [expr {$x & ~$m}] }
    lset v $n $x
}
proc vecHex {v} {
    set s ""
    for {set i [expr {[llength $v] - 1}]} {$i >= 0} {incr i -1} { append s [format %x [lindex $v $i]] }
    return $s
}
proc capBit {hex cell} {
    set idx [expr {[string length $hex] - 1 - $cell / 4}]
    if {$idx < 0} { return 0 }
    scan [string index $hex $idx] %x x
    return [expr {($x >> ($cell % 4)) & 1}]
}
proc capWord {hex cells} {
    set w 0; set b 0
    foreach c $cells { set w [expr {$w | ([capBit $hex $c] << $b)}]; incr b }
    return $w
}

# base vector: every pin high-Z; flash controls driven: FCS, FOE as given, FWE always 1
proc vecBase {fcs foe} {
    global CTRL_ALL FCS_OUT FCS_CTRL FOE_OUT FOE_CTRL FWE_OUT FWE_CTRL A_CTRL
    set v [vecNew]
    foreach c $CTRL_ALL { vecSet v $c 1 }
    vecSet v $FWE_CTRL 0; vecSet v $FWE_OUT 1
    vecSet v $FCS_CTRL 0; vecSet v $FCS_OUT $fcs
    vecSet v $FOE_CTRL 0; vecSet v $FOE_OUT $foe
    foreach c $A_CTRL { vecSet v $c 0 }
    return $v
}
proc vecAddr {vname addr} {
    upvar $vname v
    global A_OUT
    set b 0
    foreach c $A_OUT { vecSet v $c [expr {($addr >> $b) & 1}]; incr b }
}

proc shiftIR {h hex} {
    global CSEJTAG_SHIFT_READWRITE CSEJTAG_RUN_TEST_IDLE
    return [csejtag_tap shift_chain_ir $h $CSEJTAG_SHIFT_READWRITE $CSEJTAG_RUN_TEST_IDLE 0 6 $hex]
}
# The instruction register captures status bits: bit 5 = DONE released (FPGA has a design loaded),
# bit 4 = start-up housekeeping finished. (From the BSDL INSTRUCTION_CAPTURE note.)
proc fpgaStatus {h} {
    global IR_SAMPLE
    set cap [shiftIR $h $IR_SAMPLE]
    if {[scan $cap %x v] != 1} { return "FPGA status: could not read (got '$cap')" }
    set done [expr {($v >> 5) & 1}]; set init [expr {($v >> 4) & 1}]
    return [format "FPGA status: design loaded (DONE) = %s, init complete = %s  (raw %02X)" [expr {$done ? "YES" : "NO"}] [expr {$init ? "yes" : "no"}] $v]
}
proc shiftDR {h v} {
    global CSEJTAG_SHIFT_READWRITE CSEJTAG_RUN_TEST_IDLE BSRLEN
    return [csejtag_tap shift_chain_dr $h $CSEJTAG_SHIFT_READWRITE $CSEJTAG_RUN_TEST_IDLE 0 $BSRLEN [vecHex $v]]
}

proc openCable {freq} {
    global CSEJTAG_TARGET_PLATFORMUSB CSEJTAG_LOCKED_ME CSEJTAG_SCAN_DEFAULT PORT argv
    set h [csejtag_session create "writeMessage" $argv]
    csejtag_target open $h $CSEJTAG_TARGET_PLATFORMUSB 0 [list "port=$PORT" "frequency=$freq"]
    set lk [csejtag_target lock $h 5000]
    if {$lk != $CSEJTAG_LOCKED_ME} { csejtag_target close $h; error "could not lock the cable (is iMPACT still open?)" }
    csejtag_tap autodetect_chain $h $CSEJTAG_SCAN_DEFAULT
    set n [csejtag_tap get_device_count $h]
    if {$n != 1} { error "expected 1 device in the chain, found $n" }
    return $h
}
proc closeCable {h} {
    global CSEJTAG_TEST_LOGIC_RESET
    catch { csejtag_tap navigate $h $CSEJTAG_TEST_LOGIC_RESET 0 0 }
    catch { csejtag_target unlock $h }
    catch { csejtag_target close $h }
    catch { csejtag_session destroy $h }
}
proc readId {h} {
    global CSEJTAG_TEST_LOGIC_RESET CSEJTAG_SHIFT_READ CSEJTAG_RUN_TEST_IDLE
    csejtag_tap navigate $h $CSEJTAG_TEST_LOGIC_RESET 0 0
    return [csejtag_tap shift_chain_dr $h $CSEJTAG_SHIFT_READ $CSEJTAG_RUN_TEST_IDLE 0 32 0]
}
proc checkId {h} {
    global EXPECT_ID
    set id [string tolower [readId $h]]
    puts "IDCODE read: $id"
    puts [fpgaStatus $h]
    if {[string length $id] != 8 || [string range $id 1 7] != $EXPECT_ID} {
        error "IDCODE is not x$EXPECT_ID - stop and send this output"
    }
}

# Die temperature from the FPGA's built-in sensor (XADC), read through its JTAG port:
# instruction XADC_DRP (110111), 32-bit register = command(4) at bit 26, address(10) at bit 16, data(16).
# Command 1 = read; the answer comes out on the NEXT shift. Status register 0 = temperature,
# 0x20 = highest since power-on. Does not touch the flash pins (boundary scan is not active here).
proc xadcRead {h addr} {
    global CSEJTAG_SHIFT_READWRITE CSEJTAG_RUN_TEST_IDLE
    set cmd [format %08X [expr {(1 << 26) | ($addr << 16)}]]
    csejtag_tap shift_chain_dr $h $CSEJTAG_SHIFT_READWRITE $CSEJTAG_RUN_TEST_IDLE 0 32 $cmd
    catch { csejtag_tap navigate $h $CSEJTAG_RUN_TEST_IDLE 20 0 }
    set r [csejtag_tap shift_chain_dr $h $CSEJTAG_SHIFT_READWRITE $CSEJTAG_RUN_TEST_IDLE 0 32 00000000]
    if {[scan $r %x v] != 1} { error "XADC: could not read (got '$r')" }
    return [expr {$v & 0xFFFF}]
}
proc xadcDegC {code} { return [expr {$code * 503.975 / 65536.0 - 273.15}] }
proc modeTemp {} {
    global CSEJTAG_RUN_TEST_IDLE
    set h [openCable 750000]
    if {[catch {
        shiftIR $h 37
        catch { csejtag_tap navigate $h $CSEJTAG_RUN_TEST_IDLE 20 0 }
        xadcRead $h 0
        set now [xadcDegC [xadcRead $h 0]]
        set max [xadcDegC [xadcRead $h 32]]
        set note ""
        if {$now < 0 || $now > 125} { set note "  (not a believable value - ignore, check with iMPACT)" }
        if {$now >= 75 && $now <= 125} { set note "  *** HOT - above 75 C, stop and cool it ***" }
        puts [format "TEMP [clock format [clock seconds] -format %H:%M:%S]: %.1f C now, %.1f C max since power-on%s" $now $max $note]
    } err]} { puts "TEMP: could not read ($err)" }
    closeCable $h
}

proc modeId {} {
    global IR_SAMPLE D_IN A_IN FCS_IN FOE_IN FWE_IN NIB
    set h [openCable 750000]
    if {[catch {
        checkId $h
        # SAMPLE does not disturb the pins; the vector shifted in is the all-high-Z safe one
        shiftIR $h $IR_SAMPLE
        set cap [shiftDR $h [vecBase 1 1]]
        puts "boundary capture: [string length $cap] hex digits (expect $NIB)"
        puts "  pins as sampled: D=[format %04X [capWord $cap $D_IN]] A=[format %06X [capWord $cap $A_IN]] FCS_B=[capBit $cap $FCS_IN] FOE_B=[capBit $cap $FOE_IN] FWE_B=[capBit $cap $FWE_IN]"
        puts "  raw: $cap"
        puts "ID STAGE OK"
    } err]} { puts "ERROR: $err"; global errorInfo; puts $errorInfo }
    closeCable $h
}

proc modeRead {start count outfile settle freq pre} {
    global IR_SAMPLE IR_EXTEST D_IN D13_OUT D13_CTRL
    set h [openCable $freq]
    set f [open $outfile w]
    puts $f "# bscan read start=[format %06X $start] count=$count settle_ms=$settle freq=$freq pre=$pre"
    if {[catch {
        checkId $h
        set idle [vecBase 1 1]; vecAddr idle $start
        shiftIR $h $IR_SAMPLE
        shiftDR $h $idle
        shiftIR $h $IR_EXTEST
        shiftDR $h $idle
        set t0 [clock seconds]
        set rd [vecBase 0 0]
        if {$pre} {
            for {set i 0} {$i < $count} {incr i} {
                set a [expr {$start + $i}]
                set res {}
                foreach pv {-1 1 0} {
                    if {$pv >= 0} {
                        set p [vecBase 0 1]; vecAddr p $a
                        vecSet p $D13_CTRL 0; vecSet p $D13_OUT $pv
                        shiftDR $h $p
                    }
                    vecAddr rd $a
                    shiftDR $h $rd
                    if {$settle > 0} { after $settle }
                    lappend res [format %04X [capWord [shiftDR $h $rd] $D_IN]]
                }
                puts $f "[format %06X $a] [join $res " "]"
                if {($i & 255) == 255} { flush $f; puts "  $i / $count words"; flush stdout }
            }
        } else {
            vecAddr rd $start
            shiftDR $h $rd
            for {set i 0} {$i < $count} {incr i} {
                set a [expr {$start + $i}]
                if {$settle > 0} { after $settle }
                if {$i + 1 < $count} { vecAddr rd [expr {$a + 1}] }
                set cap [shiftDR $h $rd]
                puts $f "[format %06X $a] [format %04X [capWord $cap $D_IN]]"
                if {($i & 4095) == 4095} {
                    flush $f
                    set dt [expr {[clock seconds] - $t0}]; if {$dt < 1} { set dt 1 }
                    set rate [expr {double($i + 1) / $dt}]
                    puts [format "  %d / %d words, %.0f words/s, about %.0f min left" [expr {$i + 1}] $count $rate [expr {($count - $i - 1) / $rate / 60.0}]]
                    flush stdout
                }
            }
        }
        shiftDR $h $idle
        puts "READ COMPLETE: $count words written to $outfile"
        if {!$pre} {
            close $f
            set f [open "$outfile.done" w]
            puts $f "complete $count words"
        }
    } err]} { puts "ERROR: $err"; global errorInfo; puts $errorInfo; catch { shiftDR $h [vecBase 1 1] } }
    close $f
    closeCable $h
}

# watch: is the flash really driving D13 right now?  Two known words in the upgrade slot:
#   0x590010 holds 0000 (bit 13 = 0): pre-charge the line HIGH, a connected flash pulls it to 0
#   0x590014 holds FFFF (bit 13 = 1): pre-charge the line LOW,  a connected flash pulls it to 1
proc modeWatch {n interval} {
    global IR_SAMPLE IR_EXTEST D_IN D13_OUT D13_CTRL
    set h [openCable 750000]
    if {[catch {
        checkId $h
        set idle [vecBase 1 1]; vecAddr idle 0x590010
        shiftIR $h $IR_SAMPLE
        shiftDR $h $idle
        shiftIR $h $IR_EXTEST
        shiftDR $h $idle
        set t0 [clock seconds]
        set good 0
        for {set i 0} {$i < $n} {incr i} {
            set res {}
            foreach {a pv} {0x590010 1 0x590014 0} {
                set p [vecBase 0 1]; vecAddr p $a
                vecSet p $D13_CTRL 0; vecSet p $D13_OUT $pv
                shiftDR $h $p
                set rd [vecBase 0 0]; vecAddr rd $a
                shiftDR $h $rd
                after 2
                lappend res [capWord [shiftDR $h $rd] $D_IN]
            }
            set w0 [lindex $res 0]; set w1 [lindex $res 1]
            set ok [expr {(($w0 >> 13) & 1) == 0 && (($w1 >> 13) & 1) == 1}]
            set other [expr {(($w0 & 0xDFFF) == 0) && (($w1 & 0xDFFF) == 0xDFFF)}]
            if {$ok} { incr good }
            puts [format "%4d  t=%4ds  %04X %04X  %s%s" $i [expr {[clock seconds] - $t0}] $w0 $w1 \
                [expr {$ok ? "CONNECTED" : "floating"}] [expr {$other ? "" : "  (other bits wrong!)"}]]
            flush stdout
            after $interval
        }
        shiftDR $h $idle
        puts "WATCH DONE: connected on $good of $n samples"
    } err]} { puts "ERROR: $err"; global errorInfo; puts $errorInfo; catch { shiftDR $h [vecBase 1 1] } }
    closeCable $h
}

# vread: checked read. Each word is read twice, once after pre-charging D13 high and once after
# pre-charging it low. Bit 13 is accepted only if both reads agree (the flash was driving the line).
# Output: "<addr> <word> ok" or "<addr> <word-after-high> FLOAT". Stops after 2000 FLOAT words in a row.
proc modeVread {start count outfile settle freq} {
    global IR_SAMPLE IR_EXTEST D_IN D13_OUT D13_CTRL
    set h [openCable $freq]
    set f [open $outfile w]
    puts $f "# bscan vread start=[format %06X $start] count=$count settle_ms=$settle freq=$freq"
    if {[catch {
        checkId $h
        set idle [vecBase 1 1]; vecAddr idle $start
        shiftIR $h $IR_SAMPLE
        shiftDR $h $idle
        shiftIR $h $IR_EXTEST
        shiftDR $h $idle
        set t0 [clock seconds]
        set nfloat 0; set run 0; set done 0
        set ph [vecBase 0 1]; vecSet ph $D13_CTRL 0; vecSet ph $D13_OUT 1
        set pl [vecBase 0 1]; vecSet pl $D13_CTRL 0; vecSet pl $D13_OUT 0
        set rd [vecBase 0 0]
        for {set i 0} {$i < $count} {incr i} {
            set a [expr {$start + $i}]
            vecAddr ph $a; vecAddr pl $a; vecAddr rd $a
            shiftDR $h $ph
            shiftDR $h $rd
            if {$settle > 0} { after $settle }
            set w1 [capWord [shiftDR $h $pl] $D_IN]
            shiftDR $h $rd
            if {$settle > 0} { after $settle }
            set w2 [capWord [shiftDR $h $rd] $D_IN]
            if {$w1 == $w2} {
                puts $f "[format %06X $a] [format %04X $w1] ok"; set run 0
            } else {
                puts $f "[format %06X $a] [format %04X $w1] FLOAT"; incr nfloat; incr run
            }
            incr done
            if {$run >= 2000} { puts "STOPPED at word [format %06X $a]: 2000 words in a row with D13 floating"; break }
            if {($i & 1023) == 1023} {
                flush $f
                set dt [expr {[clock seconds] - $t0}]; if {$dt < 1} { set dt 1 }
                set rate [expr {double($i + 1) / $dt}]
                puts [format "  %d / %d words, %d floating, %.0f words/s, about %.0f min left" [expr {$i + 1}] $count $nfloat $rate [expr {($count - $i - 1) / $rate / 60.0}]]
                flush stdout
            }
        }
        shiftDR $h $idle
        puts "VREAD DONE: $done words, $nfloat with D13 floating, next start word [format %06X [expr {$start + $done}]]"
    } err]} { puts "ERROR: $err"; global errorInfo; puts $errorInfo; catch { shiftDR $h [vecBase 1 1] } }
    close $f
    closeCable $h
}

# ---- flash command cycles (used only by "locks" and "unlock") --------------------------------
# These send the flash's own volatile block-protection commands, from the Micron MT28EW datasheet
# (enter: 555<-AA, 2AA<-55, 555<-E0;  clear a block's lock: any<-A0, block<-01;  exit: any<-90, any<-00;
# word addresses). They change only the volatile lock bits, which also reset at every power-off.
# They never send an erase or array-program command.
proc flashWrite {h addr data} {
    global D_OUT D_CTRL FWE_OUT
    set v [vecBase 0 1]; vecAddr v $addr
    set b 0
    foreach c $D_OUT cc $D_CTRL { vecSet v $cc 0; vecSet v $c [expr {($data >> $b) & 1}]; incr b }
    shiftDR $h $v
    vecSet v $FWE_OUT 0
    shiftDR $h $v
    vecSet v $FWE_OUT 1
    shiftDR $h $v
    set r [vecBase 0 1]; vecAddr r $addr
    shiftDR $h $r
}
proc flashRead {h addr} {
    global D_IN
    set r [vecBase 0 0]; vecAddr r $addr
    shiftDR $h $r
    after 1
    return [capWord [shiftDR $h $r] $D_IN]
}
proc modeLocks {doUnlock} {
    global IR_SAMPLE IR_EXTEST
    set h [openCable 750000]
    if {[catch {
        checkId $h
        set idle [vecBase 1 1]; vecAddr idle 0
        shiftIR $h $IR_SAMPLE
        shiftDR $h $idle
        shiftIR $h $IR_EXTEST
        shiftDR $h $idle
        flashWrite $h 0x555 0xAA
        flashWrite $h 0x2AA 0x55
        flashWrite $h 0x555 0xE0
        set nl 0; set nu 0; set nx 0; set odd {}
        for {set blk 0} {$blk < 256} {incr blk} {
            set a [expr {$blk * 0x10000}]
            if {$doUnlock} {
                flashWrite $h 0 0xA0
                flashWrite $h $a 0x01
                after 2
            }
            set st [expr {[flashRead $h $a] & 0x01}]
            if {$st == 0} { incr nl } elseif {$st == 1} { incr nu } else { incr nx; lappend odd [format "%d:%02X" $blk $st] }
        }
        flashWrite $h 0 0x90
        flashWrite $h 0 0x00
        # Permanent (nonvolatile) protection: READ ONLY. Enter with 555/AA 2AA/55 555/C0, read each
        # block (bit 0: 0 = protected, 1 = not), leave with 90/00. No A0 or 80 command is ever sent
        # in this mode, so nothing can be changed. Then the lock register (555/40), also read only.
        set np 0; set nn 0; set plist {}; set lr -1
        if {!$doUnlock} {
            flashWrite $h 0x555 0xAA
            flashWrite $h 0x2AA 0x55
            flashWrite $h 0x555 0xC0
            for {set blk 0} {$blk < 256} {incr blk} {
                if {[flashRead $h [expr {$blk * 0x10000}]] & 1} { incr nn } else { incr np; lappend plist $blk }
            }
            flashWrite $h 0 0x90
            flashWrite $h 0 0x00
            flashWrite $h 0x555 0xAA
            flashWrite $h 0x2AA 0x55
            flashWrite $h 0x555 0x40
            set lr [flashRead $h 0]
            flashWrite $h 0 0x90
            flashWrite $h 0 0x00
        }
        set w0 [flashRead $h 0x590012]
        shiftDR $h $idle
        puts "temporary locks (cleared by 'unlock' or power-off) - blocks LOCKED: $nl   UNLOCKED: $nu   unexpected status: $nx [lrange $odd 0 7]"
        if {!$doUnlock} {
            puts "permanent protection bits - blocks PROTECTED: $np   not protected: $nn   [lrange $plist 0 15]"
            puts [format "lock register: %04X" $lr]
        }
        puts [format "back in read mode: word 590012 reads %04X (expect 8844 or A844)" $w0]
        if {$doUnlock} { puts "UNLOCK DONE" } else { puts "LOCK STATUS DONE" }
    } err]} { puts "ERROR: $err"; global errorInfo; puts $errorInfo; catch { shiftDR $h [vecBase 1 1] } }
    closeCable $h
}

# dread: dwell read. Each address is held for <dwell> scans in a row and every scan's capture is
# written, so the file shows how bit 13 settles while the address stays put. Read cycles only.
# Output: "<addr> <w1> <w2> ... <wN>" (w1 = first capture after the address was applied).
proc modeDread {start count outfile settle freq dwell} {
    global IR_SAMPLE IR_EXTEST D_IN
    set h [openCable $freq]
    set f [open $outfile w]
    puts $f "# bscan dread start=[format %06X $start] count=$count settle_ms=$settle freq=$freq dwell=$dwell"
    if {[catch {
        checkId $h
        set idle [vecBase 1 1]; vecAddr idle $start
        shiftIR $h $IR_SAMPLE
        shiftDR $h $idle
        shiftIR $h $IR_EXTEST
        shiftDR $h $idle
        set t0 [clock clicks -milliseconds]
        set rd [vecBase 0 0]
        vecAddr rd $start
        shiftDR $h $rd
        for {set i 0} {$i < $count} {incr i} {
            set a [expr {$start + $i}]
            set res {}
            for {set k 0} {$k < $dwell} {incr k} {
                if {$settle > 0} { after $settle }
                if {$k == $dwell - 1 && $i + 1 < $count} { vecAddr rd [expr {$a + 1}] }
                lappend res [format %04X [capWord [shiftDR $h $rd] $D_IN]]
            }
            puts $f "[format %06X $a] [join $res " "]"
            if {($i & 1023) == 1023} {
                flush $f
                set dt [expr {[clock clicks -milliseconds] - $t0}]; if {$dt < 1} { set dt 1 }
                puts [format "  %d / %d words, %.2f ms per scan, about %.0f min left" [expr {$i + 1}] $count [expr {double($dt) / (($i + 1) * $dwell)}] [expr {double($dt) / ($i + 1) * ($count - $i - 1) / 60000.0}]]
                flush stdout
            }
        }
        shiftDR $h $idle
        set dt [expr {[clock clicks -milliseconds] - $t0}]
        puts [format "DREAD COMPLETE: %d words, %.2f ms per scan, written to %s" $count [expr {double($dt) / ($count * $dwell)}] $outfile]
        close $f
        set f [open "$outfile.done" w]
        puts $f "complete $count words"
    } err]} { puts "ERROR: $err"; global errorInfo; puts $errorInfo; catch { shiftDR $h [vecBase 1 1] } }
    close $f
    closeCable $h
}

set mode [lindex $argv 0]
if {$mode == "id"} {
    modeId
} elseif {$mode == "read" && $argc >= 4} {
    scan [lindex $argv 1] %x start
    set count [lindex $argv 2]
    set outfile [lindex $argv 3]
    set settle 1; set freq 750000; set pre 0
    if {$argc > 4} { set settle [lindex $argv 4] }
    if {$argc > 5} { set freq [lindex $argv 5] }
    if {$argc > 6} { set pre [lindex $argv 6] }
    modeRead $start $count $outfile $settle $freq $pre
} elseif {$mode == "vread" && $argc >= 4} {
    scan [lindex $argv 1] %x start
    set settle 0; set freq 750000
    if {$argc > 4} { set settle [lindex $argv 4] }
    if {$argc > 5} { set freq [lindex $argv 5] }
    modeVread $start [lindex $argv 2] [lindex $argv 3] $settle $freq
} elseif {$mode == "locks"} {
    modeLocks 0
} elseif {$mode == "unlock"} {
    modeLocks 1
} elseif {$mode == "dread" && $argc >= 4} {
    scan [lindex $argv 1] %x start
    set settle 1; set freq 750000; set dwell 3
    if {$argc > 4} { set settle [lindex $argv 4] }
    if {$argc > 5} { set freq [lindex $argv 5] }
    if {$argc > 6} { set dwell [lindex $argv 6] }
    modeDread $start [lindex $argv 2] [lindex $argv 3] $settle $freq $dwell
} elseif {$mode == "temp"} {
    modeTemp
} elseif {$mode == "bench"} {
    # how much of each scan is the script itself (no cable needed)
    set rd [vecBase 0 0]
    set cap [vecHex $rd]
    set t0 [clock clicks -milliseconds]
    for {set i 0} {$i < 5000} {incr i} { vecAddr rd $i; set hx [vecHex $rd]; set w [capWord $cap $D_IN] }
    puts [format "script work per scan: %.2f ms" [expr {([clock clicks -milliseconds] - $t0) / 5000.0}]]
} elseif {$mode == "watch"} {
    set n 120; set interval 500
    if {$argc > 1} { set n [lindex $argv 1] }
    if {$argc > 2} { set interval [lindex $argv 2] }
    modeWatch $n $interval
} else {
    puts "       xtclsh bscan_flash_read.tcl watch ?samples? ?interval_ms?"
    puts "       xtclsh bscan_flash_read.tcl vread <start_word_hex> <count> <outfile> ?settle_ms? ?freq_hz?"
    puts "       xtclsh bscan_flash_read.tcl locks      (report block lock status)"
    puts "       xtclsh bscan_flash_read.tcl unlock     (clear the volatile block locks)"
    puts "       xtclsh bscan_flash_read.tcl dread <start_word_hex> <count> <outfile> ?settle_ms? ?freq_hz? ?dwell?"
    puts "usage: xtclsh bscan_flash_read.tcl id"
    puts "       xtclsh bscan_flash_read.tcl temp       (print FPGA temperature)"
    puts "       xtclsh bscan_flash_read.tcl read <start_word_hex> <count> <outfile> ?settle_ms? ?freq_hz? ?pre?"
}

if {[info exists env(BSCAN_MOCK)]} { mkreport }
