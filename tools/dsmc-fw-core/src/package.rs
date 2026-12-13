//! DSMC FW package DECRYPT + format READ — port of `tools/fw-crypto/unpack_combo.py`.
//!
//! This is the PUBLIC read/decrypt primitive. It peels a v2 package or a v3
//! "combo" (a pack of plaintext v2 packages) using the PUBLIC OAEP private keys
//! (fw_v2_privkey.der / fw_v3_privkey.der — these are OAEP-UNWRAP keys only, and
//! are already published in `tools/fw-crypto/`). It can read the TOC, read the
//! section table, and decrypt+inflate the file packs.
//!
//! It does NOT build, re-pack, or sign anything. Package-BUILD (build_v2 /
//! build_combo) and signing are PRIVATE (dsmc-fw / redtools), never here.
//!
//! Layout (found 2026-11-01):
//!
//!   v3 combo:  "DSMC" 03 | u32 toclen | 265B sig | 256B OAEP | RC4(TOC)
//!              TOC (first 0x400 of RC4 stream): u32 count,
//!                then count x { u16 camera_type, u32 file_offset, u32 size }.
//!              At each file_offset: a COMPLETE, PLAINTEXT v2 package. Only the
//!              TOC is RC4-encrypted; the slices are not.
//!
//!   v2 package: sig[256] | OAEP[256] | RC4(header) | sections
//!              Fields: at [265..521] the 256B OAEP-wrapped RC4 key, at [521..]
//!              the RC4(header). Header (RC4'd, 0x1200 read):
//!                offset 0x02 u16 camera_type
//!                offset 0x24 u8  section count N
//!                offset 0x25 N x 265B { u8 type, u32 off, u32 len, sig[256] }
//!              type 2 = manifest, type 3 = bootloader (zlib), type 4 = file pack.
//!              file pack: u8 fstype(0) | u16 count | per file:
//!                264B { u32 clen, u32 ulen, name[256] } + zlib blob (clen bytes).
//!
//! OAEP is RSA-OAEP with SHA-1 and label b"dsmc".

use std::path::{Path, PathBuf};

use rsa::pkcs1::DecodeRsaPrivateKey;
use rsa::{Oaep, RsaPrivateKey};
use sha1::Sha1;

use crate::rc4::rc4;

pub const OAEP_LABEL: &str = "dsmc";

#[derive(Debug)]
pub enum Error {
    NotV3,
    NotV2,
    Truncated,
    Key(String),
    Oaep(String),
    UnsupportedFsType(u8),
    PathTraversal(String),
    Zlib(String),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Error::NotV3 => write!(f, "not a v3 combo (expected \"DSMC\" 03)"),
            Error::NotV2 => write!(f, "not a v2 package (expected \"DSMC\" 02)"),
            Error::Truncated => write!(f, "buffer truncated"),
            Error::Key(e) => write!(f, "key load error: {e}"),
            Error::Oaep(e) => write!(f, "RSA-OAEP decrypt error: {e}"),
            Error::UnsupportedFsType(t) => write!(f, "unsupported fs type {t}"),
            Error::PathTraversal(n) => write!(f, "path traversal in firmware entry: {n:?}"),
            Error::Zlib(e) => write!(f, "zlib error: {e}"),
        }
    }
}
impl std::error::Error for Error {}

fn read_key(path: &Path) -> Result<Vec<u8>, Error> {
    std::fs::read(path).map_err(|e| Error::Key(e.to_string()))
}

fn load_key_der(der: &[u8]) -> Result<RsaPrivateKey, Error> {
    RsaPrivateKey::from_pkcs1_der(der).map_err(|e| Error::Key(e.to_string()))
}

/// RSA-OAEP(SHA1, label="dsmc") unwrap of a 256-byte block -> the RC4 key.
fn oaep_key(key: &RsaPrivateKey, blob: &[u8]) -> Result<Vec<u8>, Error> {
    let padding = Oaep::new_with_label::<Sha1, _>(OAEP_LABEL.to_string());
    key.decrypt(padding, blob).map_err(|e| Error::Oaep(e.to_string()))
}

/// One v3 TOC entry: (camera_type, file_offset, size).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TocEntry {
    pub camera_type: u16,
    pub offset: u32,
    pub size: u32,
}

/// One v2 section: (type, offset, len) — offsets relative to the v2 package start.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Section {
    pub kind: u8,
    pub off: u32,
    pub len: u32,
}

pub fn is_v2(buf: &[u8]) -> bool {
    buf.len() > 4 && &buf[..4] == b"DSMC" && buf[4] == 2
}
pub fn is_v3(buf: &[u8]) -> bool {
    buf.len() > 4 && &buf[..4] == b"DSMC" && buf[4] == 3
}

/// Parse a v3 combo TOC. `v3_key_path` = fw_v3_privkey.der.
pub fn parse_v3(buf: &[u8], v3_key_path: &Path) -> Result<Vec<TocEntry>, Error> {
    parse_v3_with(buf, || read_key(v3_key_path))
}

/// [`parse_v3`] with the PKCS#1 DER key bytes instead of a path.
pub fn parse_v3_der(buf: &[u8], v3_key_der: &[u8]) -> Result<Vec<TocEntry>, Error> {
    parse_v3_with(buf, || Ok(v3_key_der.to_vec()))
}

// The key is loaded only after the cheap magic/length checks pass.
fn parse_v3_with(
    buf: &[u8],
    v3_key_der: impl FnOnce() -> Result<Vec<u8>, Error>,
) -> Result<Vec<TocEntry>, Error> {
    if !is_v3(buf) {
        return Err(Error::NotV3);
    }
    if buf.len() < 521 + 0x400 {
        return Err(Error::Truncated);
    }
    let key = load_key_der(&v3_key_der()?)?;
    let rc4key = oaep_key(&key, &buf[265..521])?;
    let toc = rc4(&rc4key, &buf[521..521 + 0x400]);
    let n = u32::from_le_bytes(toc[0..4].try_into().unwrap()) as usize;
    if n.checked_mul(10).and_then(|x| x.checked_add(4)).is_none_or(|end| end > toc.len()) {
        return Err(Error::Truncated);
    }
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let b = &toc[4 + i * 10..14 + i * 10];
        out.push(TocEntry {
            camera_type: u16::from_le_bytes(b[0..2].try_into().unwrap()),
            offset: u32::from_le_bytes(b[2..6].try_into().unwrap()),
            size: u32::from_le_bytes(b[6..10].try_into().unwrap()),
        });
    }
    Ok(out)
}

/// Parsed v2 header: camera type, the RC4 key (to decrypt sections), sections.
pub struct V2Header {
    pub camera_type: u16,
    pub rc4_key: Vec<u8>,
    pub sections: Vec<Section>,
}

/// Parse a v2 package header. `v2_key_path` = fw_v2_privkey.der. `sl` is the whole
/// v2 package (a combo slice, or a standalone v2 file).
pub fn parse_v2(sl: &[u8], v2_key_path: &Path) -> Result<V2Header, Error> {
    parse_v2_with(sl, || read_key(v2_key_path))
}

/// [`parse_v2`] with the PKCS#1 DER key bytes instead of a path.
pub fn parse_v2_der(sl: &[u8], v2_key_der: &[u8]) -> Result<V2Header, Error> {
    parse_v2_with(sl, || Ok(v2_key_der.to_vec()))
}

fn parse_v2_with(
    sl: &[u8],
    v2_key_der: impl FnOnce() -> Result<Vec<u8>, Error>,
) -> Result<V2Header, Error> {
    if !is_v2(sl) {
        return Err(Error::NotV2);
    }
    if sl.len() < 521 + 0x1200 {
        return Err(Error::Truncated);
    }
    let key = load_key_der(&v2_key_der()?)?;
    let rc4key = oaep_key(&key, &sl[265..521])?;
    let h = rc4(&rc4key, &sl[521..521 + 0x1200]);
    let camera_type = u16::from_le_bytes(h[2..4].try_into().unwrap());
    let n = h[0x24] as usize;
    if 0x25 + n * 0x109 > h.len() {
        return Err(Error::Truncated);
    }
    let mut sections = Vec::with_capacity(n);
    for i in 0..n {
        let e = &h[0x25 + i * 0x109..0x25 + (i + 1) * 0x109];
        sections.push(Section {
            kind: e[0],
            off: u32::from_le_bytes(e[1..5].try_into().unwrap()),
            len: u32::from_le_bytes(e[5..9].try_into().unwrap()),
        });
    }
    Ok(V2Header {
        camera_type,
        rc4_key: rc4key,
        sections,
    })
}

/// A file entry inside a type-4 file pack.
pub struct PackFile {
    pub name: String,
    pub ulen: u32,
    /// Raw (still-zlib-compressed) blob of `clen` bytes.
    pub blob: Vec<u8>,
}

/// Iterate the files in a decrypted type-4 pack section (fs type 0).
pub fn read_pack(section: &[u8]) -> Result<Vec<PackFile>, Error> {
    if section.len() < 3 {
        return Err(Error::Truncated);
    }
    if section[0] != 0 {
        return Err(Error::UnsupportedFsType(section[0]));
    }
    let count = u16::from_le_bytes(section[1..3].try_into().unwrap()) as usize;
    let mut pos = 3usize;
    let mut out = Vec::with_capacity(count);
    for _ in 0..count {
        let hdr_end = pos.checked_add(264).ok_or(Error::Truncated)?;
        let e = section.get(pos..hdr_end).ok_or(Error::Truncated)?;
        let clen = u32::from_le_bytes(e[0..4].try_into().unwrap()) as usize;
        let ulen = u32::from_le_bytes(e[4..8].try_into().unwrap());
        let name_bytes = &e[8..];
        let end = name_bytes.iter().position(|&c| c == 0).unwrap_or(name_bytes.len());
        // latin1 decode (every byte maps to the same codepoint)
        let name: String = name_bytes[..end].iter().map(|&b| b as char).collect();
        let blob_end = hdr_end.checked_add(clen).ok_or(Error::Truncated)?;
        let blob = section.get(hdr_end..blob_end).ok_or(Error::Truncated)?.to_vec();
        pos += 264 + clen;
        out.push(PackFile { name, ulen, blob });
    }
    Ok(out)
}

/// A file ready to be written during extraction.
pub struct ExtractedFile {
    /// Original entry name from the pack (as the python prints it in notes).
    pub name: String,
    /// Relative path under `<out>/slot/` (traversal-checked).
    pub rel_path: String,
    pub data: Vec<u8>,
    /// Declared uncompressed length from the pack entry.
    pub ulen: u32,
    /// True iff the entry inflated AND `data.len() == ulen` (python prints a
    /// `!! size mismatch` note whenever `data.len() != ulen`).
    pub size_ok: bool,
}

/// What `extract_v2` yields: the bootloader blob and/or the slot files.
pub struct ExtractV2 {
    pub camera_type: u16,
    pub sections: Vec<Section>,
    pub bootloader: Option<Vec<u8>>,
    pub files: Vec<ExtractedFile>,
}

fn inflate(blob: &[u8]) -> Result<Vec<u8>, Error> {
    use std::io::Read;
    let mut dec = flate2::read::ZlibDecoder::new(blob);
    let mut out = Vec::new();
    dec.read_to_end(&mut out).map_err(|e| Error::Zlib(e.to_string()))?;
    Ok(out)
}

/// Decrypt + decompress a v2 package. Matches `extract_v2` in the python:
/// type 3 -> bootloader (RC4, strip 8-byte REDZLIB0-style prefix, inflate);
/// type 4 -> file pack (RC4, per-file inflate with fallback to raw).
pub fn extract_v2(sl: &[u8], v2_key_path: &Path) -> Result<ExtractV2, Error> {
    extract_from_header(sl, parse_v2(sl, v2_key_path)?)
}

/// [`extract_v2`] with the PKCS#1 DER key bytes instead of a path.
pub fn extract_v2_der(sl: &[u8], v2_key_der: &[u8]) -> Result<ExtractV2, Error> {
    extract_from_header(sl, parse_v2_der(sl, v2_key_der)?)
}

fn extract_from_header(sl: &[u8], hdr: V2Header) -> Result<ExtractV2, Error> {
    let key = &hdr.rc4_key;
    let mut bootloader = None;
    let mut files = Vec::new();
    for s in &hdr.sections {
        let start = s.off as usize;
        let end = start.checked_add(s.len as usize).ok_or(Error::Truncated)?;
        let body = sl.get(start..end).ok_or(Error::Truncated)?;
        if s.kind == 3 {
            let dec = rc4(key, body);
            let d = inflate(dec.get(8..).ok_or(Error::Truncated)?)?;
            bootloader = Some(d);
        } else if s.kind == 4 {
            let pack = rc4(key, body);
            for pf in read_pack(&pack)? {
                let (data, size_ok_raw) = match inflate(&pf.blob) {
                    Ok(d) => (d, true),
                    Err(_) => (pf.blob.clone(), false),
                };
                let size_ok = size_ok_raw && data.len() as u64 == pf.ulen as u64;
                let rel = pf.name.trim_start_matches('/');
                if rel.split('/').any(|c| c == "..") {
                    return Err(Error::PathTraversal(pf.name.clone()));
                }
                files.push(ExtractedFile {
                    name: pf.name.clone(),
                    rel_path: rel.to_string(),
                    data,
                    ulen: pf.ulen,
                    size_ok,
                });
            }
        }
    }
    Ok(ExtractV2 {
        camera_type: hdr.camera_type,
        sections: hdr.sections,
        bootloader,
        files,
    })
}

/// Resolve the default public key paths in a directory holding the .der files
/// (e.g. `tools/fw-crypto/`), mirroring the python HERE.
pub fn default_key_paths(dir: &Path) -> (PathBuf, PathBuf) {
    (dir.join("fw_v2_privkey.der"), dir.join("fw_v3_privkey.der"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn magic_detection() {
        assert!(is_v2(b"DSMC\x02rest"));
        assert!(!is_v2(b"DSMC\x03rest"));
        assert!(is_v3(b"DSMC\x03rest"));
        assert!(!is_v3(b"DSMC\x02rest"));
        assert!(!is_v2(b"XXXX"));
        assert!(!is_v3(b"XX"));
    }

    #[test]
    fn parse_v2_rejects_wrong_magic() {
        let buf = vec![b'X'; 521 + 0x1200];
        let r = parse_v2(&buf, Path::new("/nonexistent.der"));
        assert!(matches!(r, Err(Error::NotV2)));
    }

    #[test]
    fn parse_v3_rejects_truncated() {
        let mut buf = b"DSMC\x03".to_vec();
        buf.resize(100, 0); // far too short for the 521+0x400 minimum
        let r = parse_v3(&buf, Path::new("/nonexistent.der"));
        assert!(matches!(r, Err(Error::Truncated)));
    }

    #[test]
    fn read_pack_rejects_truncated_entries() {
        // fstype 0, one entry, but the section ends inside the 264-byte header
        assert!(matches!(read_pack(&[0, 1, 0, 0, 0]), Err(Error::Truncated)));
        // a header claiming a blob far past the end of the section
        let mut s = vec![0u8, 1, 0];
        let mut hdr = vec![0u8; 264];
        hdr[0..4].copy_from_slice(&u32::MAX.to_le_bytes());
        s.extend_from_slice(&hdr);
        assert!(matches!(read_pack(&s), Err(Error::Truncated)));
    }

    #[test]
    fn read_pack_rejects_bad_fstype() {
        let mut section = vec![0u8; 16];
        section[0] = 9; // unsupported fstype
        assert!(matches!(
            read_pack(&section),
            Err(Error::UnsupportedFsType(9))
        ));
    }

    #[test]
    fn default_key_paths_shape() {
        let (v2, v3) = default_key_paths(Path::new("/x/tools"));
        assert!(v2.ends_with("fw_v2_privkey.der"));
        assert!(v3.ends_with("fw_v3_privkey.der"));
    }

    // Throwaway RSA-2048 key and OAEP(SHA1, "dsmc") blobs made with `openssl`
    // (genrsa / pkeyutl), so the unwrap is checked against another implementation.
    // Hex because .gitignore excludes *.der and *.bin.
    const RC4_KEY: &[u8] = b"dsmc-test-rc4-key-0123456789abcd";

    fn unhex(s: &str) -> Vec<u8> {
        let d: Vec<u8> = s.bytes().filter(u8::is_ascii_hexdigit).collect();
        d.chunks(2)
            .map(|c| u8::from_str_radix(std::str::from_utf8(c).unwrap(), 16).unwrap())
            .collect()
    }
    fn key_der() -> Vec<u8> {
        unhex(include_str!("testdata/oaep_test_key.der.hex"))
    }

    fn zlib(data: &[u8]) -> Vec<u8> {
        use std::io::Write;
        let mut enc = flate2::write::ZlibEncoder::new(Vec::new(), Default::default());
        enc.write_all(data).unwrap();
        enc.finish().unwrap()
    }

    fn envelope(version: u8, plain_header: &[u8]) -> Vec<u8> {
        let mut out = b"DSMC".to_vec();
        out.push(version);
        out.resize(265, 0);
        out.extend(unhex(include_str!("testdata/oaep_blob.hex")));
        out.extend(rc4(RC4_KEY, plain_header));
        out
    }

    fn v3_package(count: u32, entries: &[(u16, u32, u32)]) -> Vec<u8> {
        let mut toc = vec![0u8; 0x400];
        toc[..4].copy_from_slice(&count.to_le_bytes());
        for (i, (cam, off, size)) in entries.iter().enumerate() {
            let at = 4 + i * 10;
            toc[at..at + 2].copy_from_slice(&cam.to_le_bytes());
            toc[at + 2..at + 6].copy_from_slice(&off.to_le_bytes());
            toc[at + 6..at + 10].copy_from_slice(&size.to_le_bytes());
        }
        envelope(3, &toc)
    }

    fn v2_header(camera: u16, count: u8, entries: &[(u8, u32, u32)]) -> Vec<u8> {
        let mut h = vec![0u8; 0x1200];
        h[2..4].copy_from_slice(&camera.to_le_bytes());
        h[0x24] = count;
        for (i, (kind, off, len)) in entries.iter().enumerate() {
            let at = 0x25 + i * 265;
            h[at] = *kind;
            h[at + 1..at + 5].copy_from_slice(&off.to_le_bytes());
            h[at + 5..at + 9].copy_from_slice(&len.to_le_bytes());
        }
        h
    }

    /// A whole v2 package; each section is encrypted with a fresh RC4 stream.
    fn v2_package(camera: u16, sections: &[(u8, Vec<u8>)]) -> Vec<u8> {
        let mut off = (521 + 0x1200) as u32;
        let mut entries = Vec::new();
        for (kind, body) in sections {
            entries.push((*kind, off, body.len() as u32));
            off += body.len() as u32;
        }
        let mut out = envelope(2, &v2_header(camera, sections.len() as u8, &entries));
        for (_, body) in sections {
            out.extend(rc4(RC4_KEY, body));
        }
        out
    }

    fn pack(files: &[(&[u8], u32, &[u8])]) -> Vec<u8> {
        let mut out = vec![0u8];
        out.extend((files.len() as u16).to_le_bytes());
        for (name, ulen, blob) in files {
            out.extend((blob.len() as u32).to_le_bytes());
            out.extend(ulen.to_le_bytes());
            let mut field = [0u8; 256];
            field[..name.len()].copy_from_slice(name);
            out.extend(field);
            out.extend_from_slice(blob);
        }
        out
    }

    fn key_file() -> (PathBuf, impl Drop) {
        struct Remove(PathBuf);
        impl Drop for Remove {
            fn drop(&mut self) {
                let _ = std::fs::remove_file(&self.0);
            }
        }
        use std::sync::atomic::{AtomicUsize, Ordering};
        static N: AtomicUsize = AtomicUsize::new(0);
        let p = std::env::temp_dir().join(format!(
            "dsmc-fw-core-test-key-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::write(&p, key_der()).unwrap();
        (p.clone(), Remove(p))
    }

    #[test]
    fn magic_needs_the_version_byte() {
        assert!(!is_v2(b"DSMC"));
        assert!(!is_v3(b"DSMC"));
        assert!(is_v2(b"DSMC\x02"));
        assert!(is_v3(b"DSMC\x03"));
    }

    #[test]
    fn v3_toc_entries_are_decoded() {
        let entries = [(0x0116, 0x0102_0304, 0x0506_0708), (0x15, 0x2000, 0x3000)];
        let buf = v3_package(2, &entries);
        assert_eq!(buf.len(), 521 + 0x400);
        let want: Vec<TocEntry> = entries
            .iter()
            .map(|&(camera_type, offset, size)| TocEntry {
                camera_type,
                offset,
                size,
            })
            .collect();
        assert_eq!(parse_v3_der(&buf, &key_der()).unwrap(), want);
        let (path, _guard) = key_file();
        assert_eq!(parse_v3(&buf, &path).unwrap(), want);
    }

    #[test]
    fn v3_length_and_count_limits() {
        let der = key_der();
        let buf = v3_package(0, &[]);
        assert!(matches!(
            parse_v3_der(&buf[..buf.len() - 1], &der),
            Err(Error::Truncated)
        ));
        // 4 + 102 * 10 == 0x400: the last count that fits the TOC.
        let full = parse_v3_der(&v3_package(102, &[]), &der).unwrap();
        assert_eq!(full.len(), 102);
        for n in [103, u32::MAX] {
            assert!(matches!(
                parse_v3_der(&v3_package(n, &[]), &der),
                Err(Error::Truncated)
            ));
        }
    }

    #[test]
    fn v2_header_fields_are_decoded() {
        let entries = [
            (2, 0x0102_0304, 0x0506_0708),
            (3, 0x1112_1314, 0x1516_1718),
            (4, 0x2122_2324, 0x2526_2728),
        ];
        let buf = envelope(2, &v2_header(0x1234, 3, &entries));
        assert_eq!(buf.len(), 521 + 0x1200);
        let (path, _guard) = key_file();
        for h in [
            parse_v2_der(&buf, &key_der()).unwrap(),
            parse_v2(&buf, &path).unwrap(),
        ] {
            assert_eq!(h.camera_type, 0x1234);
            assert_eq!(h.rc4_key, RC4_KEY);
            let got: Vec<(u8, u32, u32)> =
                h.sections.iter().map(|s| (s.kind, s.off, s.len)).collect();
            assert_eq!(got, entries);
        }
        assert!(matches!(
            parse_v2_der(&buf[..buf.len() - 1], &key_der()),
            Err(Error::Truncated)
        ));
    }

    #[test]
    fn v2_section_count_must_fit_the_header() {
        // (0x1200 - 0x25) / 265 == 17 whole entries.
        let der = key_der();
        let ok = parse_v2_der(&envelope(2, &v2_header(1, 17, &[])), &der).unwrap();
        assert_eq!(ok.sections.len(), 17);
        assert!(matches!(
            parse_v2_der(&envelope(2, &v2_header(1, 18, &[])), &der),
            Err(Error::Truncated)
        ));
    }

    #[test]
    fn key_and_unwrap_failures() {
        let buf = v2_package(1, &[]);
        assert!(matches!(
            parse_v2(&buf, Path::new("/nonexistent.der")),
            Err(Error::Key(_))
        ));
        assert!(matches!(
            parse_v2_der(&buf, b"not a key"),
            Err(Error::Key(_))
        ));
        let mut unlabelled = buf.clone();
        unlabelled[265..521]
            .copy_from_slice(&unhex(include_str!("testdata/oaep_blob_nolabel.hex")));
        assert!(matches!(
            parse_v2_der(&unlabelled, &key_der()),
            Err(Error::Oaep(_))
        ));
    }

    #[test]
    fn read_pack_walks_entries() {
        let long = [b'n'; 256];
        let section = pack(&[
            (b"/etc/caf\xe9", 0x0102_0304, b"first"),
            (&long, 7, b""),
            (b"z", 3, b"xyz"),
        ]);
        let files = read_pack(&section).unwrap();
        let got: Vec<(&str, u32, &[u8])> = files
            .iter()
            .map(|f| (f.name.as_str(), f.ulen, f.blob.as_slice()))
            .collect();
        let long_name = "n".repeat(256);
        assert_eq!(
            got,
            vec![
                ("/etc/caf\u{e9}", 0x0102_0304, &b"first"[..]),
                (long_name.as_str(), 7, &b""[..]),
                ("z", 3, &b"xyz"[..]),
            ]
        );
    }

    #[test]
    fn read_pack_minimum_size() {
        assert!(read_pack(&[0, 0, 0]).unwrap().is_empty());
        assert!(matches!(read_pack(&[0, 0]), Err(Error::Truncated)));
    }

    #[test]
    fn extract_v2_decrypts_and_inflates() {
        let boot = b"synthetic bootloader image".to_vec();
        let mut boot_sec = b"REDZLIB0".to_vec();
        boot_sec.extend(zlib(&boot));
        let good = zlib(b"hello");
        let short = zlib(b"abc");
        let files = pack(&[
            (b"/bin/good", 5, &good),
            (b"wrong_len", 4, &short),
            (b"stored", 6, b"not-z!"),
        ]);
        let buf = v2_package(
            0x16,
            &[(2, b"manifest".to_vec()), (3, boot_sec), (4, files)],
        );
        let (path, _guard) = key_file();
        for x in [
            extract_v2_der(&buf, &key_der()).unwrap(),
            extract_v2(&buf, &path).unwrap(),
        ] {
            assert_eq!(x.camera_type, 0x16);
            assert_eq!(x.sections.len(), 3);
            assert_eq!(x.bootloader.as_deref(), Some(boot.as_slice()));
            let got: Vec<_> = x
                .files
                .iter()
                .map(|f| {
                    let data = f.data.as_slice();
                    (&*f.name, &*f.rel_path, data, f.ulen, f.size_ok)
                })
                .collect();
            assert_eq!(
                got,
                vec![
                    ("/bin/good", "bin/good", &b"hello"[..], 5, true),
                    ("wrong_len", "wrong_len", &b"abc"[..], 4, false),
                    ("stored", "stored", &b"not-z!"[..], 6, false),
                ]
            );
        }
    }

    #[test]
    fn extract_v2_rejects_bad_sections() {
        let der = key_der();
        let run = |sections: &[(u8, Vec<u8>)]| extract_v2_der(&v2_package(1, sections), &der);
        for name in [&b".."[..], b"/../x", b"a/../../x"] {
            let sec = pack(&[(name, 0, b"")]);
            assert!(matches!(run(&[(4, sec)]), Err(Error::PathTraversal(_))));
        }
        assert!(matches!(run(&[(3, vec![0; 7])]), Err(Error::Truncated)));
        assert!(matches!(run(&[(3, vec![0; 20])]), Err(Error::Zlib(_))));
        let mut cut = vec![0; 8];
        cut.extend(zlib(&[7; 4000]));
        cut.truncate(cut.len() - 6);
        assert!(matches!(run(&[(3, cut)]), Err(Error::Zlib(_))));
        let mut short = v2_package(1, &[(2, vec![0; 10])]);
        short.pop();
        assert!(matches!(
            extract_v2_der(&short, &der),
            Err(Error::Truncated)
        ));
    }

    #[test]
    fn errors_describe_themselves() {
        for (e, needle) in [
            (Error::NotV3, "03"),
            (Error::NotV2, "02"),
            (Error::Truncated, "truncated"),
            (Error::Key("why-k".into()), "why-k"),
            (Error::Oaep("why-o".into()), "why-o"),
            (Error::UnsupportedFsType(9), "9"),
            (Error::PathTraversal("../p".into()), "../p"),
            (Error::Zlib("why-z".into()), "why-z"),
        ] {
            assert!(e.to_string().contains(needle), "{e:?}");
        }
    }
}
