name = "fintech"
data_dir = "/var/lib/fintech-nomad"
bind_addr = "127.0.0.1"
advertise {
  http = "127.0.0.1"
  rpc = "127.0.0.1"
  serf = "127.0.0.1"
}
server {
  enabled = true
  bootstrap_expect = 1
}
client {
  enabled = true
  servers = ["127.0.0.1:4647"]
  network_interface = "lo"
  host_network "private" {
    cidr = "127.0.0.1/32"
  }
  meta {
    fintech_role = "server"
  }
}
acl {
  enabled = true
}
plugin "docker" {
  config {
    volumes {
      enabled = true
    }
    gc {
      image = false
    }
  }
}
