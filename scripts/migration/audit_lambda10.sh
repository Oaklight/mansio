#!/usr/bin/env bash
# Read-only audit for the lambda10 research/benchmark host.
# This script does not write files, run benchmarks, or execute load tests.
set -euo pipefail

field() {
	printf '%-34s %s\n' "$1" "$2"
}

section() {
	printf '\n[%s]\n' "$1"
}

section identity
field host "$(hostname -f 2>/dev/null || hostname)"
field user "$(id -un)"
field date_utc "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
field kernel "$(uname -sr)"
field os "$(
	. /etc/os-release 2>/dev/null && printf '%s' "${PRETTY_NAME:-unknown}"
)"
field load_average "$(cut -d' ' -f1-3 /proc/loadavg)"
field logged_in_users "$(who 2>/dev/null | awk '{print $1}' | sort -u | wc -l)"

section runtime
field cpus "$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN)"
field cpu_model "$(awk -F': ' '/^model name/{print $2; exit}' /proc/cpuinfo)"
field memory_total "$(awk '/^MemTotal:/{printf "%.1f GiB", $2/1048576}' /proc/meminfo)"
field memory_available "$(awk '/^MemAvailable:/{printf "%.1f GiB", $2/1048576}' /proc/meminfo)"
field swap_total "$(awk '/^SwapTotal:/{printf "%.1f GiB", $2/1048576}' /proc/meminfo)"
field open_file_limit "$(ulimit -n)"

section storage
home_dir="$(readlink -f "$HOME")"
ml_lab_link="$HOME/ml_lab"
ml_lab_dir="$(readlink -f "$ml_lab_link" 2>/dev/null || true)"
field home_resolved "$home_dir"
field ml_lab_link_target "${ml_lab_dir:-MISSING}"
for path in "$home_dir" "$ml_lab_dir" /tmp /var/tmp /dev/shm; do
	[ -n "$path" ] || continue
	[ -e "$path" ] || continue
	fs="$(findmnt -no FSTYPE -T "$path" 2>/dev/null || printf unknown)"
	src="$(findmnt -no SOURCE -T "$path" 2>/dev/null || printf unknown)"
	usage="$(df -hT "$path" 2>/dev/null | awk 'NR==2 {printf "%s total, %s used, %s avail (%s)", $3, $4, $5, $6}')"
	field "$path" "$fs on $src; $usage"
done
quota_output="$(quota -s 2>&1)" && quota_rc=0 || quota_rc=$?
field quota "rc=$quota_rc ${quota_output//$'\n'/ }"
if [ -r /usr/lib/tmpfiles.d/tmp.conf ]; then
	tmpfiles_rules="$(grep -E '^[[:space:]]*[Ddq][[:space:]]+/(var/)?tmp([[:space:]]|$)' /usr/lib/tmpfiles.d/tmp.conf | tr '\n' ';')"
	field tmpfiles_tmp "${tmpfiles_rules:-none}"
fi

section scheduler
for cmd in sbatch squeue srun qsub qstat bsub bjobs runjob flux; do
	path="$(command -v "$cmd" 2>/dev/null || true)"
	field "command:$cmd" "${path:-MISSING}"
done
for dir in /etc/slurm /etc/slurm-llnl /etc/pbs /etc/torque /opt/slurm /opt/pbs; do
	if [ -e "$dir" ]; then
		field "path:$dir" PRESENT
	else
		field "path:$dir" MISSING
	fi
done
if command -v systemctl >/dev/null 2>&1; then
	field slurmd_service "$(systemctl is-active slurmd 2>&1 || true)"
fi

section tools
for cmd in python3 pip uv pytest git gh rsync sqlite3 tmux docker podman singularity apptainer module; do
	path="$(command -v "$cmd" 2>/dev/null || true)"
	field "command:$cmd" "${path:-MISSING}"
done
for py in "$(command -v python3 2>/dev/null || true)" "$ml_lab_dir/envs/pyco/bin/python3.12"; do
	[ -n "$py" ] || continue
	[ -x "$py" ] || continue
	field "python_version:$py" "$("$py" --version 2>&1)"
	field "python_sqlite:$py" "$("$py" -c 'import sqlite3; print(sqlite3.sqlite_version)' 2>&1 || true)"
	if "$py" -m pytest --version >/dev/null 2>&1; then
		field "python_pytest:$py" "$("$py" -m pytest --version 2>&1)"
	else
		field "python_pytest:$py" MISSING
	fi
done

section site
field motd "$([ -r /etc/motd ] && printf present || printf missing)"
field cgroup_self "$(tr '\n' ' ' </proc/self/cgroup)"
field shell "$SHELL"
