#!/usr/bin/env python3
"""Strict non-call-data migration allowlist for the GutsAi dual-source merge.

This module is a policy/report only. It does not connect to PostgreSQL, read
rows, rewrite IDs, or modify the existing migration tools. Only tables in
RETAIN_TABLES may be considered for migration. Invocation records and
runtime state are separate, explicit deny categories so a future importer
must not fall back to "everything not recognised".

The source catalog is embedded from the one-read inventory already produced
for Sub2API 2.30.2 (legacy) and the current Lite database (lite). Counts
are intentionally not embedded: this policy classifies table names, not rows.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Iterable, Mapping

FORMAT = "gutsai-non-call-allowlist-v1"
SOURCES = ("legacy", "lite")
CATEGORIES = ("retain", "exclude_call_records", "exclude_runtime_state", "exclude_non_scope")
TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

RETAIN_TABLES = frozenset(('account_audio_config', 'account_automation_config', 'account_groups', 'account_refresh_config', 'accounts', 'announcement_reads', 'announcements', 'api_key_groups', 'api_keys', 'auth_identities', 'auth_identity_channels', 'channel_account_stats_model_pricing', 'channel_account_stats_pricing_intervals', 'channel_account_stats_pricing_rules', 'channel_groups', 'channel_model_pricing', 'channel_monitor_request_templates', 'channel_monitor_v2_config', 'channel_monitor_v3_categories', 'channel_monitor_v3_components', 'channel_monitor_v3_config', 'channel_monitors', 'channel_operation_members', 'channel_operation_upstreams', 'channel_pricing_intervals', 'channels', 'composite_model_routes', 'error_passthrough_rules', 'global_price_catalog', 'global_price_catalog_audit', 'groups', 'groups_video_price_backup_220', 'lite_account_events', 'lite_account_load', 'lite_account_login_materials', 'lite_activity', 'lite_amount_changes', 'lite_authorizations', 'lite_cash', 'lite_checkout_attempts', 'lite_checkout_changes', 'lite_checkout_reviews', 'lite_delivery_checks', 'lite_delivery_items', 'lite_entitlements', 'lite_merchants', 'lite_new_account_logins', 'lite_order_quotes', 'lite_order_records', 'lite_phone_charge_refs', 'lite_phone_reviews', 'lite_purchase_trash', 'lite_quota_samples', 'lite_receipts', 'lite_units', 'lite_verification_costs', 'lite_week_snapshots', 'mcp_oauth_credentials', 'mcp_oauth_grants', 'openai_auth_connection_affinity', 'openai_auth_connection_policies', 'openai_auth_connections', 'openai_excel_oauth_credentials', 'openai_oauth_reauth_configs', 'openai_session_cookies', 'openai_siwc_credentials', 'ops_alert_rules', 'passkey_credentials', 'passkey_user_handles', 'procurement_merchant_names', 'procurement_prices', 'procurement_storefronts', 'promo_code_usages', 'promo_codes', 'proxies', 'quality_rule_presets', 'quality_rule_template_accounts', 'quality_rule_templates', 'redeem_codes', 'registration_ip_quotas', 'scoped_admin_api_keys', 'settings', 'subscription_plans', 'subsite_domains', 'subsite_groups', 'subsites', 'upstream_channel_bindings', 'upstream_channels', 'upstream_pools', 'user_allowed_groups', 'user_attribute_definitions', 'user_attribute_values', 'user_avatars', 'user_group_rate_multipliers', 'user_platform_quotas', 'user_provider_default_grants', 'user_subscriptions', 'users'))
EXCLUDE_CALL_RECORD_TABLES = frozenset(('account_usage_financial_pending', 'account_usage_financial_rollups', 'agent_settlement_batches', 'agent_usage_settlements', 'batch_image_events', 'batch_image_items', 'batch_image_jobs', 'batch_image_money_holds', 'billing_usage_entries', 'channel_cost_records', 'content_moderation_logs', 'content_moderation_user_actions', 'content_moderation_user_hits', 'content_moderation_user_state', 'prompt_audit_events', 'prompt_audit_jobs', 'provider_profit_account_source_history', 'provider_profit_channel_history', 'provider_profit_charges', 'provider_profit_links', 'provider_profit_manual_history', 'provider_profit_sync_runs', 'provider_spend_snapshots', 'request_capture_records', 'request_capture_tasks', 'usage_billing_dedup', 'usage_billing_dedup_archive', 'usage_billing_events', 'usage_billing_quotes', 'usage_dashboard_aggregation_watermark', 'usage_dashboard_daily', 'usage_dashboard_daily_users', 'usage_dashboard_hourly', 'usage_dashboard_hourly_users', 'usage_discount_grants', 'usage_group_daily_rollups', 'usage_group_rollup_state', 'usage_logs', 'usage_platform_quota_totals', 'video_precharges', 'video_tasks'))
EXCLUDE_RUNTIME_STATE_TABLES = frozenset(('account_auto_config_events', 'account_ops_alerts', 'account_ops_threshold_events', 'account_ops_threshold_monitors', 'account_performance_events', 'account_performance_monitors', 'account_quality_states', 'account_schedulable_timer_audit', 'account_schedulable_timers', 'account_token_guard_events', 'account_token_guard_states', 'account_token_guard_v2_accounts', 'astra_gateway_history', 'astra_scheduling_states', 'atlas_schema_revisions', 'audit_logs', 'auth_cache_invalidation_outbox', 'balance_forecast_coverage', 'balance_forecast_episodes', 'balance_forecast_outbox', 'channel_monitor_aggregation_watermark', 'channel_monitor_daily_rollups', 'channel_monitor_histories', 'channel_monitor_v2_error_metrics_1m', 'channel_monitor_v2_error_metrics_rollup', 'channel_monitor_v2_latency_histograms_1m', 'channel_monitor_v2_latency_histograms_rollup', 'channel_monitor_v2_metrics_1m', 'channel_monitor_v2_metrics_rollup', 'channel_monitor_v2_user_metrics_1m', 'channel_monitor_v2_user_metrics_rollup', 'channel_monitor_v2_watermarks', 'channel_monitor_v3_probe_results', 'idempotency_records', 'mcp_oauth_codes', 'oauth_429_account_epochs', 'oauth_429_request_dedup', 'oauth_429_tasks', 'oauth_app_bindings', 'oauth_app_codes', 'oauth_app_grants', 'oauth_app_sessions', 'oauth_initial_proxy_daily_usage', 'oauth_initial_proxy_reservations', 'openai_auth_connection_usage', 'openai_oauth_reauth_tasks', 'openai_session_export_tasks', 'openai_totp_rotations', 'ops_alert_events', 'ops_error_logs', 'ops_ingress_reject_aggregates', 'ops_job_heartbeats', 'ops_metrics_daily', 'ops_metrics_hourly', 'ops_network_minutes', 'ops_system_log_cleanup_audits', 'ops_system_logs', 'ops_system_metrics', 'pending_auth_sessions', 'qq_bot_autonomous_decisions', 'qq_bot_autonomous_seen', 'qq_bot_autonomous_state', 'qq_bot_bind_requests', 'qq_bot_bindings', 'qq_bot_conversations', 'qq_bot_daily_usage', 'qq_bot_email_bind_requests', 'qq_bot_email_limits', 'qq_bot_group_messages', 'qq_bot_groups', 'qq_bot_health_snapshots', 'qq_bot_incoming_images', 'qq_bot_jobs', 'qq_bot_members', 'qq_bot_message_references', 'qq_bot_moderation_events', 'qq_bot_moderation_incidents', 'qq_bot_moderation_members', 'qq_bot_moderation_operations', 'qq_bot_moderation_rates', 'qq_bot_pending_image_plans', 'qq_bot_periodic_growth_progress', 'qq_bot_price_snapshots', 'qq_bot_spam_report_sources', 'qq_bot_spam_reports', 'qq_bot_transfer_history', 'qq_bot_transfer_requests', 'quality_oauth_401_streaks', 'quality_probe_batch_runs', 'quality_probe_batches', 'regional_auth_streams', 'regional_broker_operations', 'regional_budget_allocations', 'regional_cutover_evidence', 'regional_funds_imports', 'regional_funds_members', 'regional_key_queue', 'regional_live_handoffs', 'regional_local_leases', 'regional_local_requests', 'regional_local_slot_grants', 'regional_local_slots', 'regional_primary_requests', 'regional_primary_slots', 'regional_quota_leases', 'regional_runtime_members', 'regional_scheduler_streams', 'regional_settled_events', 'regional_slot_budgets', 'regional_slot_cancellations', 'regional_slot_grants', 'regional_slot_issue_rejections', 'regional_usage_outbox', 'scheduled_test_plans', 'scheduled_test_results', 'scheduler_outbox', 'scheduler_outbox_retries', 'schema_migrations', 'security_penalty_events', 'security_penalty_releases', 'security_penalty_subjects', 'security_secrets', 'support_ticket_ai_reviews', 'support_ticket_attachments', 'support_ticket_messages', 'support_ticket_penalty_events', 'support_ticket_violations', 'support_tickets', 'team_activity', 'team_request_leases', 'usage_cleanup_tasks'))
SOURCE_TABLES = {
    'legacy': frozenset(('account_auto_config_events', 'account_groups', 'account_ops_alerts', 'account_ops_threshold_events', 'account_ops_threshold_monitors', 'account_performance_events', 'account_performance_monitors', 'account_profit_legacy_buckets', 'account_quality_states', 'account_schedulable_timer_audit', 'account_schedulable_timers', 'account_token_guard_events', 'account_token_guard_states', 'account_token_guard_v2_accounts', 'account_usage_financial_pending', 'account_usage_financial_rollups', 'accounts', 'agent_group_rates', 'agent_settlement_batches', 'agent_usage_settlements', 'ai_ops_actions', 'ai_ops_capacity_incidents', 'ai_ops_controls', 'ai_ops_fallback_policies', 'ai_ops_policy', 'ai_ops_probes', 'ai_ops_proposals', 'announcement_reads', 'announcements', 'api_key_groups', 'api_keys', 'astra_gateway_history', 'astra_scheduling_states', 'atlas_schema_revisions', 'audit_logs', 'auth_cache_invalidation_outbox', 'auth_identities', 'auth_identity_channels', 'auth_identity_migration_reports', 'auto_credit_audit', 'auto_credit_cache_outbox', 'auto_credit_config', 'auto_credit_email_outbox', 'auto_credit_ledger', 'balance_forecast_coverage', 'balance_forecast_episodes', 'balance_forecast_outbox', 'batch_image_events', 'batch_image_items', 'batch_image_jobs', 'batch_image_money_holds', 'billing_balance_pending', 'billing_balance_settlements', 'billing_usage_entries', 'binance_payment_allocations', 'binance_payment_receipts', 'catfk_orders', 'channel_account_stats_model_pricing', 'channel_account_stats_pricing_intervals', 'channel_account_stats_pricing_rules', 'channel_groups', 'channel_model_pricing', 'channel_monitor_aggregation_watermark', 'channel_monitor_daily_rollups', 'channel_monitor_histories', 'channel_monitor_request_templates', 'channel_monitor_v2_candy_results', 'channel_monitor_v2_config', 'channel_monitor_v2_error_metrics_1m', 'channel_monitor_v2_error_metrics_rollup', 'channel_monitor_v2_latency_histograms_1m', 'channel_monitor_v2_latency_histograms_rollup', 'channel_monitor_v2_metrics_1m', 'channel_monitor_v2_metrics_rollup', 'channel_monitor_v2_user_metrics_1m', 'channel_monitor_v2_user_metrics_rollup', 'channel_monitor_v2_watermarks', 'channel_monitor_v3_categories', 'channel_monitor_v3_components', 'channel_monitor_v3_config', 'channel_monitor_v3_probe_results', 'channel_monitors', 'channel_operation_members', 'channel_operation_upstreams', 'channel_pricing_intervals', 'channels', 'codex_harvest_flow_events', 'codex_harvest_learning_epoch', 'codex_harvest_nodes', 'composite_model_routes', 'content_moderation_logs', 'content_moderation_user_actions', 'content_moderation_user_hits', 'content_moderation_user_state', 'controlled_experiment_attempts', 'controlled_experiments', 'cyber_policy_evidence', 'deleted_api_key_audits', 'error_passthrough_rules', 'gemini_cached_contents', 'global_price_catalog', 'global_price_catalog_audit', 'groups', 'groups_video_price_backup_220', 'idempotency_records', 'identity_adoption_decisions', 'key_risk_control', 'key_risk_deliveries', 'key_risk_events', 'key_risk_outbox', 'key_risk_outbox_items', 'key_risk_recipients', 'lottery_accounts', 'lottery_contributions', 'lottery_draws', 'lottery_invitations', 'lottery_invite_links', 'lottery_ledger', 'lottery_pools', 'lottery_prizes', 'mature_provider_alerts', 'mature_provider_key_operations', 'mature_providers', 'mcp_oauth_codes', 'mcp_oauth_credentials', 'mcp_oauth_grants', 'new_api_account_bindings', 'new_api_site_authorizations', 'oauth_429_account_epochs', 'oauth_429_request_dedup', 'oauth_429_tasks', 'oauth_app_bindings', 'oauth_app_codes', 'oauth_app_grants', 'oauth_app_sessions', 'oauth_apps', 'oauth_initial_proxy_daily_usage', 'oauth_initial_proxy_reservations', 'okx_payment_allocations', 'okx_payment_receipts', 'openai_auth_connection_affinity', 'openai_auth_connection_policies', 'openai_auth_connection_usage', 'openai_auth_connections', 'openai_excel_oauth_credentials', 'openai_oauth_reauth_configs', 'openai_oauth_reauth_tasks', 'openai_session_cookies', 'openai_session_export_tasks', 'openai_siwc_credentials', 'openai_totp_rotations', 'ops_alert_events', 'ops_alert_rules', 'ops_error_logs', 'ops_ingress_reject_aggregates', 'ops_job_heartbeats', 'ops_metrics_daily', 'ops_metrics_hourly', 'ops_network_minutes', 'ops_system_log_cleanup_audits', 'ops_system_logs', 'ops_system_metrics', 'orphan_allowed_groups_audit', 'passkey_credentials', 'passkey_user_handles', 'payment_audit_logs', 'payment_orders', 'payment_provider_instances', 'pelican_group_test_daily_costs', 'pelican_group_test_plans', 'pelican_group_test_results', 'pelican_question_bank_rounds', 'pelican_question_banks', 'pelican_showcase_items', 'pending_auth_sessions', 'personal_transfer_leases', 'personal_transfer_reviews', 'promo_code_usages', 'promo_codes', 'prompt_audit_events', 'prompt_audit_jobs', 'provider_profit_account_source_history', 'provider_profit_channel_history', 'provider_profit_charges', 'provider_profit_links', 'provider_profit_manual_history', 'provider_profit_sync_runs', 'provider_spend_snapshots', 'proxies', 'qq_bot_autonomous_decisions', 'qq_bot_autonomous_seen', 'qq_bot_autonomous_state', 'qq_bot_bind_requests', 'qq_bot_bindings', 'qq_bot_conversations', 'qq_bot_daily_usage', 'qq_bot_email_bind_requests', 'qq_bot_email_limits', 'qq_bot_group_messages', 'qq_bot_groups', 'qq_bot_growth_amount_day_progress', 'qq_bot_health_snapshots', 'qq_bot_incoming_images', 'qq_bot_jobs', 'qq_bot_lottery_chance_grants', 'qq_bot_lottery_draws', 'qq_bot_members', 'qq_bot_message_references', 'qq_bot_moderation_events', 'qq_bot_moderation_incidents', 'qq_bot_moderation_members', 'qq_bot_moderation_operations', 'qq_bot_moderation_rates', 'qq_bot_pending_image_plans', 'qq_bot_periodic_growth_progress', 'qq_bot_price_snapshots', 'qq_bot_ranking_claims', 'qq_bot_ranking_config_versions', 'qq_bot_ranking_settlements', 'qq_bot_reward_attempts', 'qq_bot_reward_codes', 'qq_bot_reward_limits', 'qq_bot_rewards', 'qq_bot_spam_report_sources', 'qq_bot_spam_reports', 'qq_bot_transfer_history', 'qq_bot_transfer_requests', 'quality_oauth_401_streaks', 'quality_probe_batch_runs', 'quality_probe_batches', 'quality_rule_presets', 'quality_rule_template_accounts', 'quality_rule_templates', 'recharge_coupon_issuances', 'recharge_coupon_orders', 'recharge_coupon_templates', 'redeem_codes', 'regional_auth_streams', 'regional_broker_operations', 'regional_budget_allocations', 'regional_cutover_evidence', 'regional_funds_imports', 'regional_funds_members', 'regional_key_queue', 'regional_live_handoffs', 'regional_local_leases', 'regional_local_requests', 'regional_local_slot_grants', 'regional_local_slots', 'regional_prices', 'regional_primary_requests', 'regional_primary_slots', 'regional_quota_leases', 'regional_runtime_members', 'regional_scheduler_streams', 'regional_settled_events', 'regional_slot_budgets', 'regional_slot_cancellations', 'regional_slot_grants', 'regional_slot_issue_rejections', 'regional_usage_outbox', 'registration_ip_quotas', 'request_capture_records', 'request_capture_tasks', 'scheduled_test_plans', 'scheduled_test_results', 'scheduler_outbox', 'scheduler_outbox_retries', 'schema_migrations', 'scoped_admin_api_keys', 'security_penalty_events', 'security_penalty_releases', 'security_penalty_subjects', 'security_secrets', 'settings', 'sub2api_plugin_bindings', 'sub2api_plugin_installations', 'subscription_plans', 'subsite_domains', 'subsite_groups', 'subsites', 'support_ticket_messages', 'support_tickets', 'team_access_requests', 'team_activity', 'team_deposit_windows', 'team_invitation_acceptances', 'team_invitations', 'team_members', 'team_request_leases', 'team_usage_daily', 'team_wallet_ledger', 'teams', 'tls_fingerprint_profiles', 'upstream_channel_bindings', 'upstream_channels', 'usage_billing_dedup', 'usage_billing_dedup_archive', 'usage_billing_events', 'usage_billing_quotes', 'usage_cleanup_tasks', 'usage_dashboard_aggregation_watermark', 'usage_dashboard_daily', 'usage_dashboard_daily_users', 'usage_dashboard_hourly', 'usage_dashboard_hourly_users', 'usage_discount_grants', 'usage_discount_policy', 'usage_group_daily_rollups', 'usage_group_rollup_state', 'usage_logs', 'usage_platform_quota_totals', 'user_affiliate_ledger', 'user_affiliates', 'user_allowed_groups', 'user_attribute_definitions', 'user_attribute_values', 'user_avatars', 'user_group_rate_multipliers', 'user_platform_quotas', 'user_provider_default_grants', 'user_recharge_coupons', 'user_subscriptions', 'users', 'video_precharges', 'video_tasks')),
    'lite': frozenset(('account_audio_config', 'account_automation_config', 'account_groups', 'account_refresh_config', 'accounts', 'announcement_reads', 'announcements', 'api_keys', 'atlas_schema_revisions', 'audit_logs', 'auth_cache_invalidation_outbox', 'auth_identities', 'auth_identity_channels', 'auth_identity_migration_reports', 'batch_image_events', 'batch_image_items', 'batch_image_jobs', 'billing_usage_entries', 'channel_account_stats_model_pricing', 'channel_account_stats_pricing_intervals', 'channel_account_stats_pricing_rules', 'channel_groups', 'channel_model_pricing', 'channel_monitor_aggregation_watermark', 'channel_monitor_daily_rollups', 'channel_monitor_histories', 'channel_monitor_request_templates', 'channel_monitor_v2_config', 'channel_monitor_v2_error_metrics_1m', 'channel_monitor_v2_error_metrics_rollup', 'channel_monitor_v2_latency_histograms_1m', 'channel_monitor_v2_latency_histograms_rollup', 'channel_monitor_v2_metrics_1m', 'channel_monitor_v2_metrics_rollup', 'channel_monitor_v2_user_metrics_1m', 'channel_monitor_v2_user_metrics_rollup', 'channel_monitor_v2_watermarks', 'channel_monitors', 'channel_pricing_intervals', 'channels', 'composite_model_routes', 'content_moderation_logs', 'deleted_api_key_audits', 'error_passthrough_rules', 'gemini_cached_contents', 'groups', 'groups_video_price_backup_220', 'idempotency_records', 'identity_adoption_decisions', 'lite_account_events', 'lite_account_load', 'lite_account_login_materials', 'lite_activity', 'lite_amount_changes', 'lite_authorizations', 'lite_cash', 'lite_checkout_attempts', 'lite_checkout_changes', 'lite_checkout_reviews', 'lite_delivery_checks', 'lite_delivery_items', 'lite_entitlements', 'lite_merchants', 'lite_new_account_logins', 'lite_operations', 'lite_order_quotes', 'lite_order_records', 'lite_phone_charge_refs', 'lite_phone_reviews', 'lite_purchase_trash', 'lite_quota_samples', 'lite_receipts', 'lite_removed', 'lite_units', 'lite_upstream_deletions', 'lite_verification_costs', 'lite_week_snapshots', 'mcp_oauth_codes', 'mcp_oauth_credentials', 'mcp_oauth_grants', 'ops_alert_events', 'ops_alert_rules', 'ops_error_logs', 'ops_ingress_reject_aggregates', 'ops_job_heartbeats', 'ops_metrics_daily', 'ops_metrics_hourly', 'ops_system_log_cleanup_audits', 'ops_system_logs', 'ops_system_metrics', 'orphan_allowed_groups_audit', 'passkey_credentials', 'passkey_user_handles', 'payment_audit_logs', 'payment_orders', 'payment_provider_instances', 'pending_auth_sessions', 'procurement_merchant_names', 'procurement_prices', 'procurement_storefronts', 'promo_code_usages', 'promo_codes', 'prompt_audit_events', 'prompt_audit_jobs', 'proxies', 'redeem_codes', 'scheduled_test_plans', 'scheduled_test_results', 'scheduler_outbox', 'schema_migrations', 'scoped_admin_api_keys', 'security_secrets', 'settings', 'sub2api_plugin_bindings', 'sub2api_plugin_installations', 'subscription_plans', 'tls_fingerprint_profiles', 'usage_billing_dedup', 'usage_billing_dedup_archive', 'usage_cleanup_tasks', 'usage_dashboard_aggregation_watermark', 'usage_dashboard_daily', 'usage_dashboard_daily_users', 'usage_dashboard_hourly', 'usage_dashboard_hourly_users', 'usage_group_daily_rollups', 'usage_group_rollup_state', 'usage_logs', 'user_affiliate_ledger', 'user_affiliates', 'user_allowed_groups', 'user_attribute_definitions', 'user_attribute_values', 'user_avatars', 'user_group_rate_multipliers', 'user_platform_quotas', 'user_provider_default_grants', 'user_subscriptions', 'users')),
}
TARGET_TABLES = frozenset(('account_auto_config_events', 'account_groups', 'account_ops_alerts', 'account_ops_threshold_events', 'account_ops_threshold_monitors', 'account_performance_events', 'account_performance_monitors', 'account_profit_legacy_buckets', 'account_quality_states', 'account_schedulable_timer_audit', 'account_schedulable_timers', 'account_token_guard_events', 'account_token_guard_states', 'account_token_guard_v2_accounts', 'account_usage_financial_pending', 'account_usage_financial_rollups', 'accounts', 'agent_group_rates', 'agent_settlement_batches', 'agent_usage_settlements', 'ai_ops_actions', 'ai_ops_capacity_incidents', 'ai_ops_controls', 'ai_ops_fallback_policies', 'ai_ops_policy', 'ai_ops_probes', 'ai_ops_proposals', 'announcement_reads', 'announcements', 'api_key_groups', 'api_keys', 'astra_gateway_history', 'astra_scheduling_states', 'atlas_schema_revisions', 'audit_logs', 'auth_cache_invalidation_outbox', 'auth_identities', 'auth_identity_channels', 'auth_identity_migration_reports', 'auto_credit_audit', 'auto_credit_cache_outbox', 'auto_credit_config', 'auto_credit_email_outbox', 'auto_credit_ledger', 'balance_forecast_coverage', 'balance_forecast_episodes', 'balance_forecast_outbox', 'batch_image_events', 'batch_image_items', 'batch_image_jobs', 'batch_image_money_holds', 'billing_balance_pending', 'billing_balance_settlements', 'billing_usage_entries', 'binance_payment_allocations', 'binance_payment_receipts', 'catfk_orders', 'channel_account_stats_model_pricing', 'channel_account_stats_pricing_intervals', 'channel_account_stats_pricing_rules', 'channel_cost_records', 'channel_groups', 'channel_model_pricing', 'channel_monitor_aggregation_watermark', 'channel_monitor_daily_rollups', 'channel_monitor_histories', 'channel_monitor_request_templates', 'channel_monitor_v2_candy_results', 'channel_monitor_v2_config', 'channel_monitor_v2_error_metrics_1m', 'channel_monitor_v2_error_metrics_rollup', 'channel_monitor_v2_latency_histograms_1m', 'channel_monitor_v2_latency_histograms_rollup', 'channel_monitor_v2_metrics_1m', 'channel_monitor_v2_metrics_rollup', 'channel_monitor_v2_user_metrics_1m', 'channel_monitor_v2_user_metrics_rollup', 'channel_monitor_v2_watermarks', 'channel_monitor_v3_categories', 'channel_monitor_v3_components', 'channel_monitor_v3_config', 'channel_monitor_v3_probe_results', 'channel_monitors', 'channel_operation_members', 'channel_operation_upstreams', 'channel_pricing_intervals', 'channels', 'codex_harvest_flow_events', 'codex_harvest_learning_epoch', 'codex_harvest_nodes', 'composite_model_routes', 'content_moderation_logs', 'content_moderation_user_actions', 'content_moderation_user_hits', 'content_moderation_user_state', 'controlled_experiment_attempts', 'controlled_experiments', 'cyber_policy_evidence', 'deleted_api_key_audits', 'error_passthrough_rules', 'gemini_cached_contents', 'global_price_catalog', 'global_price_catalog_audit', 'groups', 'groups_video_price_backup_220', 'idempotency_records', 'identity_adoption_decisions', 'key_risk_control', 'key_risk_deliveries', 'key_risk_events', 'key_risk_outbox', 'key_risk_outbox_items', 'key_risk_recipients', 'lottery_accounts', 'lottery_contributions', 'lottery_draws', 'lottery_invitations', 'lottery_invite_links', 'lottery_ledger', 'lottery_pools', 'lottery_prizes', 'mature_provider_alerts', 'mature_provider_key_operations', 'mature_providers', 'mcp_oauth_codes', 'mcp_oauth_credentials', 'mcp_oauth_grants', 'new_api_account_bindings', 'new_api_site_authorizations', 'oauth_429_account_epochs', 'oauth_429_request_dedup', 'oauth_429_tasks', 'oauth_app_bindings', 'oauth_app_codes', 'oauth_app_grants', 'oauth_app_sessions', 'oauth_apps', 'oauth_initial_proxy_daily_usage', 'oauth_initial_proxy_reservations', 'okx_payment_allocations', 'okx_payment_receipts', 'openai_auth_connection_affinity', 'openai_auth_connection_policies', 'openai_auth_connection_usage', 'openai_auth_connections', 'openai_excel_oauth_credentials', 'openai_oauth_reauth_configs', 'openai_oauth_reauth_tasks', 'openai_session_cookies', 'openai_session_export_tasks', 'openai_siwc_credentials', 'openai_totp_rotations', 'ops_alert_events', 'ops_alert_rules', 'ops_error_logs', 'ops_ingress_reject_aggregates', 'ops_job_heartbeats', 'ops_metrics_daily', 'ops_metrics_hourly', 'ops_network_minutes', 'ops_system_log_cleanup_audits', 'ops_system_logs', 'ops_system_metrics', 'orphan_allowed_groups_audit', 'passkey_credentials', 'passkey_user_handles', 'payment_audit_logs', 'payment_orders', 'payment_provider_instances', 'pelican_group_test_daily_costs', 'pelican_group_test_plans', 'pelican_group_test_results', 'pelican_personal_banks', 'pelican_question_bank_rounds', 'pelican_question_banks', 'pelican_self_tests', 'pelican_showcase_items', 'pending_auth_sessions', 'personal_transfer_leases', 'personal_transfer_reviews', 'promo_code_usages', 'promo_codes', 'prompt_audit_events', 'prompt_audit_jobs', 'provider_profit_account_source_history', 'provider_profit_channel_history', 'provider_profit_charges', 'provider_profit_links', 'provider_profit_manual_history', 'provider_profit_sync_runs', 'provider_spend_snapshots', 'proxies', 'qq_bot_autonomous_decisions', 'qq_bot_autonomous_seen', 'qq_bot_autonomous_state', 'qq_bot_bind_requests', 'qq_bot_bindings', 'qq_bot_conversations', 'qq_bot_daily_usage', 'qq_bot_email_bind_requests', 'qq_bot_email_limits', 'qq_bot_group_messages', 'qq_bot_groups', 'qq_bot_growth_amount_day_progress', 'qq_bot_health_snapshots', 'qq_bot_incoming_images', 'qq_bot_jobs', 'qq_bot_lottery_chance_grants', 'qq_bot_lottery_draws', 'qq_bot_members', 'qq_bot_message_references', 'qq_bot_moderation_events', 'qq_bot_moderation_incidents', 'qq_bot_moderation_members', 'qq_bot_moderation_operations', 'qq_bot_moderation_rates', 'qq_bot_pending_image_plans', 'qq_bot_periodic_growth_progress', 'qq_bot_price_snapshots', 'qq_bot_ranking_claims', 'qq_bot_ranking_config_versions', 'qq_bot_ranking_settlements', 'qq_bot_reward_attempts', 'qq_bot_reward_codes', 'qq_bot_reward_limits', 'qq_bot_rewards', 'qq_bot_spam_report_sources', 'qq_bot_spam_reports', 'qq_bot_transfer_history', 'qq_bot_transfer_requests', 'quality_oauth_401_streaks', 'quality_probe_batch_runs', 'quality_probe_batches', 'quality_rule_presets', 'quality_rule_template_accounts', 'quality_rule_templates', 'recharge_coupon_issuances', 'recharge_coupon_orders', 'recharge_coupon_templates', 'redeem_codes', 'regional_auth_streams', 'regional_broker_operations', 'regional_budget_allocations', 'regional_cutover_evidence', 'regional_funds_imports', 'regional_funds_members', 'regional_key_queue', 'regional_live_handoffs', 'regional_local_leases', 'regional_local_requests', 'regional_local_slot_grants', 'regional_local_slots', 'regional_prices', 'regional_primary_requests', 'regional_primary_slots', 'regional_quota_leases', 'regional_runtime_members', 'regional_scheduler_streams', 'regional_settled_events', 'regional_slot_budgets', 'regional_slot_cancellations', 'regional_slot_grants', 'regional_slot_issue_rejections', 'regional_usage_outbox', 'registration_ip_quotas', 'request_capture_records', 'request_capture_tasks', 'scheduled_test_plans', 'scheduled_test_results', 'scheduler_outbox', 'scheduler_outbox_retries', 'schema_migrations', 'scoped_admin_api_keys', 'security_penalty_events', 'security_penalty_releases', 'security_penalty_subjects', 'security_secrets', 'settings', 'sub2api_plugin_bindings', 'sub2api_plugin_installations', 'subscription_plans', 'subsite_domains', 'subsite_groups', 'subsite_user_group_rates', 'subsites', 'support_ticket_ai_reviews', 'support_ticket_attachments', 'support_ticket_messages', 'support_ticket_penalty_events', 'support_ticket_violations', 'support_tickets', 'team_access_requests', 'team_activity', 'team_deposit_windows', 'team_invitation_acceptances', 'team_invitations', 'team_members', 'team_request_leases', 'team_usage_daily', 'team_wallet_ledger', 'teams', 'tls_fingerprint_profiles', 'upstream_channel_bindings', 'upstream_channels', 'upstream_pools', 'usage_billing_dedup', 'usage_billing_dedup_archive', 'usage_billing_events', 'usage_billing_quotes', 'usage_cleanup_tasks', 'usage_dashboard_aggregation_watermark', 'usage_dashboard_daily', 'usage_dashboard_daily_users', 'usage_dashboard_hourly', 'usage_dashboard_hourly_users', 'usage_discount_grants', 'usage_discount_policy', 'usage_group_daily_rollups', 'usage_group_rollup_state', 'usage_logs', 'usage_platform_quota_totals', 'user_affiliate_ledger', 'user_affiliates', 'user_allowed_groups', 'user_attribute_definitions', 'user_attribute_values', 'user_avatars', 'user_group_rate_multipliers', 'user_platform_quotas', 'user_provider_default_grants', 'user_recharge_coupons', 'user_subscriptions', 'users', 'video_precharges', 'video_tasks'))
KNOWN_SOURCE_TABLES = frozenset().union(*SOURCE_TABLES.values())
EXCLUDE_NON_SCOPE_TABLES = frozenset(
    table for table in KNOWN_SOURCE_TABLES
    if table not in RETAIN_TABLES
    and table not in EXCLUDE_CALL_RECORD_TABLES
    and table not in EXCLUDE_RUNTIME_STATE_TABLES
)

REASONS = {
    "retain": "approved non-call data: account, credential, identity, proxy, user, key, group, channel, configuration, or Lite business history",
    "exclude_call_records": "explicitly excluded invocation, usage, media-request, billing-usage, or call aggregation data",
    "exclude_runtime_state": "explicitly excluded ephemeral runtime, queue, cache, monitor, metric, audit, schema, or operational state",
    "exclude_non_scope": "real source table, but outside this migration allowlist; do not import implicitly",
}

class AllowlistError(ValueError):
    """Fixed policy/input error used by the CLI and tests."""

def normalize_table_name(value: str) -> str:
    if not isinstance(value, str):
        raise AllowlistError("invalid_table_name")
    table = value.strip()
    if table.startswith("public."):
        table = table[7:]
    if not TABLE_RE.fullmatch(table):
        raise AllowlistError("invalid_table_name")
    return table

def classify_table(table: str) -> str | None:
    """Return the policy category, or None for a table never seen here."""
    table = normalize_table_name(table)
    if table in RETAIN_TABLES:
        return "retain"
    if table in EXCLUDE_CALL_RECORD_TABLES:
        return "exclude_call_records"
    if table in EXCLUDE_RUNTIME_STATE_TABLES:
        return "exclude_runtime_state"
    if table in EXCLUDE_NON_SCOPE_TABLES:
        return "exclude_non_scope"
    return None

def is_migratable(table: str) -> bool:
    return classify_table(table) == "retain"

def _normalize_tables(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({normalize_table_name(value) for value in values}))

def _source_map(source_tables: Mapping[str, Iterable[str]] | None) -> dict[str, tuple[str, ...]]:
    if source_tables is None:
        return {source: tuple(sorted(tables)) for source, tables in SOURCE_TABLES.items()}
    result: dict[str, tuple[str, ...]] = {}
    for source, values in source_tables.items():
        if source not in SOURCES:
            raise AllowlistError("invalid_source")
        result[source] = _normalize_tables(values)
    if not result:
        raise AllowlistError("missing_sources")
    return result

def build_report(
    source_tables: Mapping[str, Iterable[str]] | None = None,
    target_tables: Iterable[str] | None = None,
) -> dict:
    """Build a deterministic JSON-serialisable policy report.

    source_tables may be omitted to use the embedded real-source catalog, or
    supplied as {"legacy": [...], "lite": [...]}. target_tables is optional;
    when present, retained source tables missing from the candidate target
    schema are reported without changing the policy decision.
    """
    sources = _source_map(source_tables)
    target = None if target_tables is None else frozenset(_normalize_tables(target_tables))
    report_sources = {}
    all_unknown: dict[str, list[str]] = {}
    for source, tables in sorted(sources.items()):
        grouped = {category: [] for category in CATEGORIES}
        unknown = []
        for table in tables:
            category = classify_table(table)
            if category is None:
                unknown.append(table)
            else:
                grouped[category].append(table)
        all_unknown[source] = unknown
        item = {
            "observed_tables": list(tables),
            "counts": {category: len(grouped[category]) for category in CATEGORIES},
            "tables": {category: grouped[category] for category in CATEGORIES},
            "unknown_tables": unknown,
        }
        if target is not None:
            item["retained_missing_from_target"] = sorted(set(grouped["retain"]) - target)
        report_sources[source] = item
    return {
        "format": FORMAT,
        "policy": "non_call_data_only",
        "status": "ok" if not any(all_unknown.values()) else "blocked_unknown_tables",
        "sources": report_sources,
        "allowlist": {
            "retain": sorted(RETAIN_TABLES),
            "exclude_call_records": sorted(EXCLUDE_CALL_RECORD_TABLES),
            "exclude_runtime_state": sorted(EXCLUDE_RUNTIME_STATE_TABLES),
            "exclude_non_scope": sorted(EXCLUDE_NON_SCOPE_TABLES),
        },
        "category_reasons": REASONS.copy(),
        "guardrails": {
            "usage_logs_retained": "usage_logs" in RETAIN_TABLES,
            "runtime_state_retained": bool(RETAIN_TABLES & EXCLUDE_RUNTIME_STATE_TABLES),
            "unknown_tables_block_import": True,
            "new_api_wallet_or_customer_merge": False,
        },
    }

def parse_table_file(path: str | Path) -> tuple[str, ...]:
    """Parse public.name\tcount or one table name per line."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise AllowlistError("table_file_unreadable") from exc
    values: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.isdigit() and not values:
            continue
        table = line.split("\t", 1)[0].split(",", 1)[0].strip()
        values.append(normalize_table_name(table))
    return _normalize_tables(values)

def _text_list(values: list[str]) -> str:
    return ", ".join(values) if values else "-"

def render_text(report: Mapping) -> str:
    lines = [
        f"format: {report['format']}",
        f"policy: {report['policy']}",
        f"status: {report['status']}",
    ]
    for source, item in sorted(report["sources"].items()):
        lines.append(f"[{source}]")
        lines.append(f"observed: {len(item['observed_tables'])}")
        for category in CATEGORIES:
            lines.append(f"{category}: {item['counts'][category]}")
        lines.append(f"unknown: {_text_list(item['unknown_tables'])}")
        if "retained_missing_from_target" in item:
            lines.append(f"retained_missing_from_target: {_text_list(item['retained_missing_from_target'])}")
    lines.append("guardrails:")
    for key, value in report["guardrails"].items():
        lines.append(f"  {key}: {str(value).lower() if isinstance(value, bool) else value}")
    return "\n".join(lines) + "\n"

def _parse_source_arg(value: str) -> tuple[str, Path]:
    if "=" not in value:
        raise AllowlistError("invalid_source_table_file")
    source, path = value.split("=", 1)
    if source not in SOURCES or not path:
        raise AllowlistError("invalid_source_table_file")
    return source, Path(path)

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--source-table-file", action="append", default=[], metavar="SOURCE=PATH")
    parser.add_argument("--target-table-file", metavar="PATH")
    args = parser.parse_args(argv)
    try:
        source_tables = None
        if args.source_table_file:
            source_tables = {}
            for value in args.source_table_file:
                source, path = _parse_source_arg(value)
                if source in source_tables:
                    raise AllowlistError("duplicate_source")
                source_tables[source] = parse_table_file(path)
        target_tables = parse_table_file(args.target_table_file) if args.target_table_file else None
        report = build_report(source_tables, target_tables)
    except AllowlistError as exc:
        if args.format == "json":
            print(json.dumps({"format": FORMAT, "status": "blocked", "reason": str(exc)}, sort_keys=True))
        else:
            print(f"format: {FORMAT}\nstatus: blocked\nreason: {exc}")
        return 2
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(render_text(report), end="")
    return 0 if report["status"] == "ok" else 1

if __name__ == "__main__":
    sys.exit(main())
