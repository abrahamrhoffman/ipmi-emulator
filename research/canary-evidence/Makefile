CXX ?= c++
CXXFLAGS ?= -O2
STRICT := -std=c++17 -Wall -Wextra -Wpedantic -Werror -ffp-contract=off
PY := python3 -B

.PHONY: check demo tables clean
check: gate probe
	$(PY) -m unittest discover -v

demo: gate probe
	$(PY) exercise.py

tables:
	$(PY) design.py
	$(PY) combined.py
	$(PY) chart.py

gate: gate.cpp
	$(CXX) $(CXXFLAGS) $(STRICT) $< -o $@

probe: probe.cpp
	$(CXX) $(CXXFLAGS) $(STRICT) $< -o $@

clean:
	rm -f gate probe
