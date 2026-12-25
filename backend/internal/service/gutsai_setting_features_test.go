//go:build unit

package service

import (
	"context"
	"testing"

	"github.com/Wei-Shaw/sub2api/internal/gutsai/profile"
	"github.com/stretchr/testify/require"
)

func TestGutsAIRegistrationVeto(t *testing.T) {
	for _, value := range []string{"true", "false", ""} {
		repo := &settingRepoStub{values: map[string]string{SettingKeyRegistrationEnabled: value}}
		settings := NewSettingService(repo, nil)
		ctx := context.Background()
		require.False(t, settings.IsRegistrationEnabled(profile.WithSelfRegistrationDisabled(ctx)))
		require.Zero(t, repo.getValueCalls)
		require.Equal(t, value == "true", settings.IsRegistrationEnabled(ctx))
	}
}

func TestGutsAIOAuthLoginOnly(t *testing.T) {
	admin := &User{ID: 42, Email: "admin@example.invalid", Username: "admin", Role: RoleAdmin, Status: StatusActive}
	users := &userRepoStub{user: admin}
	auth := newAuthService(users, map[string]string{SettingKeyRegistrationEnabled: "true"}, nil, nil)
	auth.refreshTokenCache = &refreshTokenCacheStub{}
	ctx := profile.WithSelfRegistrationDisabled(context.Background())

	// LinuxDo can go directly from the callback to login-or-create.
	pair, user, err := auth.LoginOrRegisterOAuthWithTokenPairAndPromoCode(ctx, admin.Email, "", "", "", "", "linuxdo")
	require.NoError(t, err)
	require.NotNil(t, pair)
	require.Equal(t, admin.ID, user.ID)
	require.Equal(t, RoleAdmin, user.Role)

	const newcomer = "new@example.invalid"
	_, _, err = auth.LoginOrRegisterOAuthWithTokenPairAndPromoCode(ctx, newcomer, "", "", "", "", "linuxdo")
	require.ErrorIs(t, err, ErrRegDisabled)
	// OIDC's verified-email shortcut shares its creation path with GitHub and Google.
	for _, source := range []string{"oidc", "github", "google"} {
		_, created, err := auth.createEmailOAuthUser(ctx, newcomer, "", source, "", "")
		require.ErrorIs(t, err, ErrRegDisabled, source)
		require.False(t, created)
	}
	require.Empty(t, users.created)
}
