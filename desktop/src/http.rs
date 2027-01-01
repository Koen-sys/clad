//! The little HTTP the program's own pages need (update window, local mode): one request per connection, on 127.0.0.1 only.
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::time::Duration;

use ring::rand::{SecureRandom, SystemRandom};

/// status, content type, body
pub type Reply = (&'static str, &'static str, Vec<u8>);

/// 128 random bits for the path of a page.
pub fn token() -> Option<String> {
    let mut bytes = [0u8; 16];
    SystemRandom::new().fill(&mut bytes).ok()?;
    Some(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

/// Reads one request and answers it with what `route(method, target, host headers, origin headers)` says.
pub fn answer(mut stream: TcpStream, route: impl FnOnce(&str, &str, &[String], &[String]) -> Reply) -> Option<()> {
    stream.set_nonblocking(false).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(10))).ok()?;
    stream.set_write_timeout(Some(Duration::from_secs(10))).ok()?;
    let mut reader = BufReader::new((&stream).take(16 * 1024));
    let mut line = String::new();
    reader.read_line(&mut line).ok()?;
    let mut parts = line.split(' ');
    let (method, target) = (parts.next()?.to_string(), parts.next()?.to_string());
    let (mut host, mut origin) = (Vec::new(), Vec::new());
    loop {
        let mut header = String::new();
        if reader.read_line(&mut header).ok()? == 0 {
            return None;
        }
        if header.trim_end().is_empty() {
            break;
        }
        let (name, value) = header.split_once(':')?;
        if name.eq_ignore_ascii_case("host") {
            host.push(value.trim().to_string());
        } else if name.eq_ignore_ascii_case("origin") {
            origin.push(value.trim().to_string());
        }
    }
    let (status, kind, body) = route(&method, &target, &host, &origin);
    let head = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\
         X-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'; \
         script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; font-src data:; connect-src 'self'; frame-ancestors 'none'\r\nCross-Origin-Opener-Policy: same-origin\r\n\r\n",
        body.len()
    );
    stream.write_all(head.as_bytes()).ok()?;
    stream.write_all(&body).ok()
}
