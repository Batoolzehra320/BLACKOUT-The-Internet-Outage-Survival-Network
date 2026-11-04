import socket

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.bind(("0.0.0.0", 8080))
s.listen()
print("Server is waiting on port 8080...")

conn, addr = s.accept()
print("Someone connected:", addr)

request = conn.recv(4096)
print("They asked:", request)

conn.sendall(b"BOP/1.0 200 LIVE\r\nContent-Length: 5\r\n\r\nhello")
conn.close()