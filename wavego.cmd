@echo off
rem Laptop-hosted 2.4 GHz hotspot: OpenMV has static .99; WAVEGO gets DHCP.
rem Discover the dog's current address instead of assuming it stayed .202.
call run.cmd --openmv-wifi 192.168.137.99:8081 --robot auto %*
