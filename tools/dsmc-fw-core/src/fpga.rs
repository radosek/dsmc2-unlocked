//! DSMC2 LSB-FPGA bitstream unpack (read-only).
//!
//! The on-NAND `lsbfpga/wlsbfpga.{4,5}.bin` file is:
//!   * an 18-byte RED peripheral container + a length word, then
//!   * a raw **zlib** stream (`78 9c`) at file offset 0x1a, which inflates to an
//!     **11.0 MiB Xilinx 7-series configuration bitstream**, stored in a
//!     byte-reordered (SPI-config) form.
//!
//! The deinterleave that recovers a standard `.bit` is, per raw byte:
//!   **bit-reverse the byte, then swap adjacent bytes (halfword swap)** — the
//!   `RH` order. Applied, the canonical Xilinx header decodes cleanly: the sync
//!   word `AA 99 55 66` lands at byte 48, followed by NOP / CMD / COR0 /
//!   **IDCODE** / CMD=START / FDRI. The IDCODE identifies the exact part
//!   (`0x03651093` = Kintex-7 **XC7K325T**).
//!
//! No key, no encryption — purely compression + a fixed bit/byte permutation.
//! This is the read side only; nothing here writes a camera or repacks.

/// Xilinx 7-series sync word, big-endian, as it appears in a valid `.bit`.
pub const XILINX_SYNC: [u8; 4] = [0xAA, 0x99, 0x55, 0x66];

/// zlib stream magic (default-compression header) the container wraps.
const ZLIB_MAGIC: [u8; 2] = [0x78, 0x9c];

/// Standard zlib inflate (flate2), for the FPGA container's compression layer.
fn inflate_zlib(data: &[u8]) -> Result<Vec<u8>, std::io::Error> {
    use std::io::Read;
    let mut out = Vec::new();
    flate2::read::ZlibDecoder::new(data).read_to_end(&mut out)?;
    Ok(out)
}

/// A decoded LSB-FPGA bitstream plus the identity read out of it.
pub struct Bitstream {
    /// The deinterleaved, ready-to-use Xilinx `.bit` config stream.
    pub bits: Vec<u8>,
    /// Byte offset of the `AA995566` sync word (48 for a well-formed stream).
    pub sync_off: Option<usize>,
    /// The 32-bit IDCODE parsed from the config stream, if the IDCODE write
    /// packet (`0x30018001`) was found.
    pub idcode: Option<u32>,
}

impl Bitstream {
    /// A human label for the IDCODE, for the known DSMC2 part.
    pub fn part(&self) -> &'static str {
        match self.idcode {
            Some(0x0365_1093) => "Kintex-7 XC7K325T",
            Some(_) => "Xilinx 7-series (unrecognised IDCODE)",
            None => "unknown (no IDCODE packet)",
        }
    }
}

/// Precomputed per-byte bit-reversal table.
const fn build_bitrev() -> [u8; 256] {
    let mut t = [0u8; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut r = 0u8;
        let mut b = 0;
        while b < 8 {
            r = (r << 1) | ((i as u8 >> b) & 1);
            b += 1;
        }
        t[i] = r;
        i += 1;
    }
    t
}
static BITREV: [u8; 256] = build_bitrev();

/// Apply the `RH` deinterleave in place: bit-reverse each byte, then swap
/// adjacent byte pairs. Operates on the already-inflated payload.
fn deinterleave(mut raw: Vec<u8>) -> Vec<u8> {
    for b in raw.iter_mut() {
        *b = BITREV[*b as usize];
    }
    let n = raw.len();
    let mut i = 0;
    while i + 1 < n {
        raw.swap(i, i + 1);
        i += 2;
    }
    raw
}

/// Find the zlib stream inside the container. The stream begins at the first
/// `78 9c` at or after the fixed 0x1a offset (searched, not assumed, so a
/// variant with a longer header still decodes).
fn find_zlib(buf: &[u8]) -> Result<usize, String> {
    buf.get(0x1a..)
        .and_then(|tail| tail.windows(2).position(|w| w == ZLIB_MAGIC))
        .map(|at| at + 0x1a)
        .ok_or_else(|| "no zlib stream (78 9c) found in container".to_string())
}

/// Locate the big-endian `AA995566` sync word.
fn find_sync(bits: &[u8]) -> Option<usize> {
    bits.windows(4).position(|w| w == XILINX_SYNC)
}

/// Parse the IDCODE: the 7-series IDCODE *write* packet is the type-1 header
/// `0x30018001` followed by the 32-bit IDCODE, big-endian.
fn find_idcode(bits: &[u8]) -> Option<u32> {
    const IDCODE_HDR: [u8; 4] = [0x30, 0x01, 0x80, 0x01];
    let p = bits.windows(4).position(|w| w == IDCODE_HDR)?;
    let v = bits.get(p + 4..p + 8)?;
    Some(u32::from_be_bytes([v[0], v[1], v[2], v[3]]))
}

/// Decode a `wlsbfpga.N.bin` container into a standard Xilinx configuration
/// bitstream (compiled config for part identification, not editable logic).
///
/// `buf` is the whole on-disk file. Returns the deinterleaved `.bit` plus the
/// sync offset and IDCODE found in it.
pub fn unpack(buf: &[u8]) -> Result<Bitstream, String> {
    let z = find_zlib(buf)?;
    let raw = inflate_zlib(&buf[z..]).map_err(|e| format!("zlib inflate failed: {e}"))?;
    let bits = deinterleave(raw);
    let sync_off = find_sync(&bits);
    let idcode = find_idcode(&bits);
    Ok(Bitstream { bits, sync_off, idcode })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bitrev_is_an_involution() {
        for x in 0u16..256 {
            assert_eq!(BITREV[BITREV[x as usize] as usize], x as u8);
        }
    }

    #[test]
    fn deinterleave_roundtrips_pairs() {
        // bit-reverse + swap, applied twice, returns the original for even len.
        let a = vec![0x12u8, 0x34, 0x56, 0x78];
        let once = deinterleave(a.clone());
        let twice = deinterleave(once);
        assert_eq!(a, twice);
    }

    fn zlib(data: &[u8]) -> Vec<u8> {
        use std::io::Write;
        let mut enc = flate2::write::ZlibEncoder::new(Vec::new(), Default::default());
        enc.write_all(data).unwrap();
        enc.finish().unwrap()
    }

    /// `.bit` -> on-NAND byte order, the inverse of the documented `RH` order.
    fn to_nand_order(bits: &[u8]) -> Vec<u8> {
        let mut out = bits.to_vec();
        for i in 0..out.len() / 2 {
            out.swap(2 * i, 2 * i + 1);
        }
        out.iter().map(|b| b.reverse_bits()).collect()
    }

    fn container(zlib_at: usize, stream: &[u8]) -> Vec<u8> {
        let mut out = vec![0u8; zlib_at];
        out.extend_from_slice(stream);
        out
    }

    /// Sync word at byte 48 and an IDCODE write as the last two words.
    fn bitfile(idcode: u32) -> Vec<u8> {
        let mut bits = vec![0xFFu8; 48];
        bits.extend([0xAA, 0x99, 0x55, 0x66]);
        bits.extend([0x20, 0, 0, 0]);
        bits.extend([0x30, 0x01, 0x80, 0x01]);
        bits.extend(idcode.to_be_bytes());
        bits
    }

    #[test]
    fn deinterleave_known_vector() {
        // 01 02 03 04 05 -> bit-reversed 80 40 C0 20 A0 -> pairs swapped.
        assert_eq!(
            deinterleave(vec![0x01, 0x02, 0x03, 0x04, 0x05]),
            vec![0x40, 0x80, 0x20, 0xC0, 0xA0]
        );
        assert_eq!(deinterleave(vec![]), Vec::<u8>::new());
        assert_eq!(deinterleave(vec![0x0F]), vec![0xF0]);
    }

    #[test]
    fn unpack_recovers_the_bitstream() {
        let bits = bitfile(0x0365_1093);
        let got = unpack(&container(0x1a, &zlib(&to_nand_order(&bits)))).unwrap();
        assert_eq!(got.bits, bits);
        assert_eq!(got.sync_off, Some(48));
        assert_eq!(got.idcode, Some(0x0365_1093));
        assert_eq!(got.part(), "Kintex-7 XC7K325T");
    }

    #[test]
    fn part_labels_unknown_and_missing_idcode() {
        let mut b = Bitstream {
            bits: vec![],
            sync_off: None,
            idcode: Some(0x0362_D093),
        };
        assert_eq!(b.part(), "Xilinx 7-series (unrecognised IDCODE)");
        b.idcode = None;
        assert_eq!(b.part(), "unknown (no IDCODE packet)");
    }

    #[test]
    fn missing_or_cut_off_markers() {
        assert_eq!(find_sync(&[0xAA, 0x99, 0x55]), None);
        assert_eq!(find_idcode(&[0; 16]), None);
        let bits = bitfile(0x1234_5678);
        assert_eq!(find_idcode(&bits[..bits.len() - 1]), None);
    }

    #[test]
    fn zlib_offset_prefers_the_documented_one() {
        let mut buf = vec![0u8; 0x1c];
        buf[2..4].copy_from_slice(&ZLIB_MAGIC);
        buf[0x1a..0x1c].copy_from_slice(&ZLIB_MAGIC);
        assert_eq!(find_zlib(&buf), Ok(0x1a));
    }

    #[test]
    fn zlib_offset_is_searched_otherwise() {
        assert_eq!(find_zlib(&container(40, &ZLIB_MAGIC)), Ok(40));
        for len in [0, 1, 5, 0x1b, 64] {
            assert!(find_zlib(&vec![0; len]).is_err());
        }
    }

    #[test]
    fn unpack_rejects_bad_input() {
        assert!(unpack(&[0; 64]).is_err());
        let z = zlib(&[3; 4000]);
        assert!(unpack(&container(0x1a, &z[..z.len() - 6])).is_err());
    }

    #[test]
    fn find_zlib_ignores_magic_before_the_payload_offset() {
        let mut buf = container(40, &ZLIB_MAGIC);
        buf[4..6].copy_from_slice(&ZLIB_MAGIC);
        assert_eq!(find_zlib(&buf), Ok(40));
    }
}
