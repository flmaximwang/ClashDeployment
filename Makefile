PYTHON ?= python3

BUILD_SCRIPT := scripts/build-rules.py
STASH_OVERRIDE := overrides/stash/overrides/General.stoverride
PY_FILES := scripts/build-rules.py \
	scripts/build_rules/*.py \
	deployment/metacubexd/metaxd.py \
	deployment/metacubexd/metaxdctl.py \
	deployment/metacubexd/node-dns-fix.py

.PHONY: help build build-mihomo build-verge build-stash check verify

help: ## 显示可用命令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

build: ## 从 config/base.yaml + config/rules/*.yaml 编译三端产物
	$(PYTHON) $(BUILD_SCRIPT)

build-mihomo: ## 仅编译 Mihomo / MetaCubeXD 产物
	$(PYTHON) $(BUILD_SCRIPT) --target mihomo

build-verge: ## 仅编译 Clash Verge Rev 产物
	$(PYTHON) $(BUILD_SCRIPT) --target verge

build-stash: ## 仅编译 Stash 产物
	$(PYTHON) $(BUILD_SCRIPT) --target stash

check: ## 检查三端产物是否与 config/ 源文件同步
	$(PYTHON) $(BUILD_SCRIPT) --check

verify: check ## 校验编译同步、Python 语法及 Stash 引用闭包
	$(PYTHON) -m py_compile $(PY_FILES)
	@if command -v ruby >/dev/null 2>&1; then \
		ruby -ryaml -e '\
			c = YAML.load_file("$(STASH_OVERRIDE)"); \
			groups = c["proxy-groups"].map { |g| g["name"] }; \
			providers = (c["rule-providers"] || {}).keys; \
			builtins = %w[DIRECT REJECT REJECT-DROP]; \
			bad_g = c["proxy-groups"].flat_map { |g| Array(g["proxies"]) }.uniq.reject { |p| groups.include?(p) || builtins.include?(p) }; \
			bad_r = c["rules"].map { |r| ps = r.split(",").map(&:strip); ps.last == "no-resolve" ? ps[-2] : ps.last }.uniq.reject { |t| groups.include?(t) || builtins.include?(t) }; \
			bad_s = c["rules"].select { |r| r.start_with?("RULE-SET,") }.map { |r| r.split(",")[1].strip }.uniq.reject { |p| providers.include?(p) }; \
			abort "bad group refs: #{bad_g}" unless bad_g.empty?; \
			abort "bad rule targets: #{bad_r}" unless bad_r.empty?; \
			abort "bad rule-sets: #{bad_s}" unless bad_s.empty?; \
			puts "OK: Stash version=#{c["version"]}, groups=#{groups.size}, providers=#{providers.size}, rules=#{c["rules"].size}"; \
		'; \
	else \
		echo "跳过 Stash Ruby 校验（未安装 ruby）"; \
	fi
