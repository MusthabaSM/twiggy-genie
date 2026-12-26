import { useState, type FormEvent } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Button } from '../../components/ui/Button';
import { DietaryBadge, ErrorBanner } from '../../components/ui/Display';
import { PasswordField, SelectField, TextField } from '../../components/ui/Fields';
import { ApiError } from '../../lib/api/client';
import { cn } from '../../components/ui/cn';
import { DIET_OPTIONS, SUPPORTED_CITIES, type CityName, type DietType } from '../../types/api';
import { useAuth } from './AuthContext';
import { AuthSplitLayout } from './AuthSplitLayout';

interface SignupErrors {
  email?: string;
  password?: string;
}

export function SignupPage() {
  const { signup } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const rawFrom = (location.state as { from?: unknown } | null)?.from;
  const safeFrom =
    typeof rawFrom === 'string' &&
    rawFrom.startsWith('/') &&
    !rawFrom.startsWith('//') &&
    rawFrom !== '/login' &&
    rawFrom !== '/signup'
      ? rawFrom
      : null;

  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [city, setCity] = useState<CityName>('Bengaluru');
  const [diet, setDiet] = useState<DietType>('veg');
  const [errors, setErrors] = useState<SignupErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const validate = () => {
    const next: SignupErrors = {};
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      next.email = 'Enter your email address.';
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      next.email = 'Enter a valid email address.';
    }
    if (!password) {
      next.password = 'Create a password with at least 8 characters.';
    } else if (password.length < 8) {
      next.password = 'Password must be at least 8 characters.';
    }
    setErrors(next);
    return Object.keys(next).length === 0;
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    setFormError(null);
    if (!validate()) return;

    setSubmitting(true);
    try {
      await signup({
        email: email.trim(),
        password,
        full_name: fullName.trim() || null,
        city,
        diet,
      });
      navigate('/onboarding', { replace: true });
    } catch (err) {
      setFormError(
        err instanceof ApiError
          ? err.message
          : 'Unable to create your account right now. Please try again.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthSplitLayout
      title="Create your account"
      subtitle="Set your city and dietary preference first. Allergen exclusions and budget come next."
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        {formError && <ErrorBanner title="Could not create account" message={formError} />}

        <TextField
          label="Full name"
          name="full_name"
          autoComplete="name"
          optional
          placeholder="How should Genie greet you?"
          value={fullName}
          onChange={(e) => setFullName(e.target.value)}
        />

        <TextField
          label="Email address"
          name="email"
          type="email"
          autoComplete="email"
          inputMode="email"
          required
          placeholder="you@example.com"
          value={email}
          error={errors.email}
          onChange={(e) => {
            setEmail(e.target.value);
            if (errors.email) setErrors((prev) => ({ ...prev, email: undefined }));
          }}
        />

        <PasswordField
          label="Password"
          name="password"
          autoComplete="new-password"
          required
          placeholder="At least 8 characters"
          hint="Use 8 or more characters."
          value={password}
          error={errors.password}
          onChange={(e) => {
            setPassword(e.target.value);
            if (errors.password) setErrors((prev) => ({ ...prev, password: undefined }));
          }}
        />

        <SelectField
          label="City"
          name="city"
          value={city}
          onChange={(e) => setCity(e.target.value as CityName)}
          options={SUPPORTED_CITIES.map((c) => ({ value: c, label: c }))}
        />

        <fieldset className="space-y-2">
          <legend className="text-[13.5px] font-semibold text-ink">Dietary preference</legend>
          <div className="grid grid-cols-2 gap-2">
            {DIET_OPTIONS.map((opt) => {
              const selected = diet === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => setDiet(opt.value)}
                  className={cn(
                    'flex cursor-pointer flex-col items-start gap-1 rounded-[12px] border px-3 py-2.5 text-left transition-all duration-150',
                    selected
                      ? 'border-brand-600 bg-brand-50 ring-1 ring-brand-200'
                      : 'border-border-strong bg-surface hover:border-stone-400 hover:bg-surface-subtle',
                  )}
                >
                  <DietaryBadge diet={opt.value} compact />
                  <span className="text-[12px] leading-snug text-ink-secondary">
                    {opt.description}
                  </span>
                </button>
              );
            })}
          </div>
        </fieldset>

        <div className="pt-1">
          <Button type="submit" fullWidth size="lg" loading={submitting}>
            {submitting ? 'Creating account…' : 'Continue to preferences'}
          </Button>
        </div>

        <p className="pt-2 text-center text-sm text-ink-secondary">
          Already have an account?{' '}
          <Link
            to="/login"
            state={safeFrom ? { from: safeFrom } : undefined}
            className="font-semibold text-brand-700 underline-offset-4 hover:underline"
          >
            Sign in
          </Link>
        </p>
      </form>
    </AuthSplitLayout>
  );
}
