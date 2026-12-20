//! Tiny dashboard server on 127.0.0.1 (this Mac only): the page plus the two JSON files, read fresh on each request.

use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;

const PAGE: &str = include_str!("../dashboard/index.html");

fn reply(mut s: TcpStream, code: &str, ctype: &str, body: &[u8]) {
    let head = format!("HTTP/1.1 {code}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n", body.len());
    let _ = s.write_all(head.as_bytes());
    let _ = s.write_all(body);
}

fn handle(s: TcpStream, out: &Path) {
    let mut line = String::new();
    if BufReader::new(&s).read_line(&mut line).is_err() {
        return;
    }
    let path = line.split_whitespace().nth(1).unwrap_or("/").split('?').next().unwrap_or("/").to_string();
    match path.as_str() {
        "/" | "/index.html" => reply(s, "200 OK", "text/html; charset=utf-8", PAGE.as_bytes()),
        "/backtest.json" | "/live.json" => match std::fs::read(out.join(&path[1..])) {
            Ok(b) => reply(s, "200 OK", "application/json", &b),
            Err(_) => reply(s, "404 Not Found", "application/json", b"{}"),
        },
        _ => reply(s, "404 Not Found", "text/plain", b"not found"),
    }
}

pub fn serve(out: &Path, port: u16) {
    let l = TcpListener::bind(("127.0.0.1", port)).expect("port in use");
    println!("dashboard: http://127.0.0.1:{port}");
    for s in l.incoming().flatten() {
        let o = out.to_path_buf();
        std::thread::spawn(move || handle(s, &o));
    }
}
