import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  Container, Box, Card, CardHeader, CardContent, TextField, Button, Alert, Typography, Grid,
} from '@mui/material';
import { authApi, apiErrorMessage } from '../api';

/** Must match MIN_PASSWORD_LENGTH in the backend's auth_views.py. */
const MIN_PASSWORD_LENGTH = 8;

/** Where a one-time link (made by `manage.py reset_user_passwords`) lets a user choose a new password. */
export default function ResetPasswordPage() {
  const { uid = '', token = '' } = useParams();
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`The password must have at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (password !== confirm) {
      setError('The two passwords are not the same.');
      return;
    }
    setLoading(true);
    try {
      await authApi.confirmPasswordReset(uid, token, password);
      setDone(true);
    } catch (error: unknown) {
      setError(apiErrorMessage(error, 'Could not set the password. Please try again.'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <Container sx={{ pt: 8, pb: 8 }}>
      <Grid container spacing={5} alignItems="center" justifyContent="center">
        <Grid size={{ xs: 12, sm: 8, md: 5 }}>
          <Card elevation={6}>
            <CardHeader title="Choose a new password" sx={{ bgcolor: 'grey.50', py: 2.5, borderBottom: '1px solid', borderColor: 'divider' }} />
            <CardContent sx={{ p: 4 }}>
              {done ? (
                <>
                  <Alert severity="success" sx={{ mb: 3 }}>Your password is set. You can log in now.</Alert>
                  <Button fullWidth component={Link} to="/login" variant="contained" size="large">Log in</Button>
                </>
              ) : (
                <>
                  {error && <Alert severity="warning" onClose={() => setError('')} sx={{ mb: 3 }}>{error}</Alert>}
                  <Box component="form" onSubmit={submit}>
                    <TextField fullWidth label="New password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required disabled={loading} autoComplete="new-password" sx={{ mb: 3 }} />
                    <TextField fullWidth label="Repeat the new password" type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required disabled={loading} autoComplete="new-password" sx={{ mb: 3 }} />
                    <Button fullWidth type="submit" variant="contained" size="large" disabled={loading}>
                      {loading ? 'Saving…' : 'Set password'}
                    </Button>
                    <Typography variant="body2" sx={{ textAlign: 'center', mt: 3 }}>
                      The link works once. If it does not work, ask an administrator for a new one.
                    </Typography>
                  </Box>
                </>
              )}
            </CardContent>
          </Card>
        </Grid>
      </Grid>
    </Container>
  );
}
