import { useState, type FormEvent } from 'react';
import { ShieldAlert, MapPin, Pencil } from 'lucide-react';
import { Button } from '../../components/ui/Button';
import { DietaryBadge, ErrorBanner, PreferenceChip } from '../../components/ui/Display';
import { SelectField, TextField } from '../../components/ui/Fields';
import { cn } from '../../components/ui/cn';
import { ApiError } from '../../lib/api/client';
import {
  ALLERGEN_OPTIONS,
  DIET_OPTIONS,
  SUPPORTED_CITIES,
  type AllergenCode,
  type CityName,
  type DietType,
  type ProfileResponse,
  type ProfileUpdateRequest,
} from '../../types/api';

interface PreferencesFormProps {
  profile: ProfileResponse;
  onSave: (payload: ProfileUpdateRequest) => Promise<ProfileResponse>;
  submitLabel: string;
  secondaryAction?: React.ReactNode;
  showFullName?: boolean;
  compactSummaryCityDiet?: boolean;
  prioritizeDeliveryAndAllergens?: boolean;
  onSaved?: (updated: ProfileResponse) => void;
}

export function PreferencesForm({
  profile,
  onSave,
  submitLabel,
  secondaryAction,
  showFullName = true,
  compactSummaryCityDiet = false,
  prioritizeDeliveryAndAllergens = false,
  onSaved,
}: PreferencesFormProps) {
  const [fullName, setFullName] = useState(profile.full_name ?? '');
  const [address, setAddress] = useState(profile.address ?? '');
  const [city, setCity] = useState<CityName>(
    SUPPORTED_CITIES.includes(profile.city as CityName) ? (profile.city as CityName) : 'Bengaluru',
  );
  const [diet, setDiet] = useState<DietType>(profile.diet);
  const [allergens, setAllergens] = useState<AllergenCode[]>(profile.allergens);
  const [budget, setBudget] = useState(profile.default_budget ?? '');
  const [editingBasics, setEditingBasics] = useState(!compactSummaryCityDiet);
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const toggleAllergen = (code: AllergenCode) => {
    setAllergens((prev) =>
      prev.includes(code) ? prev.filter((item) => item !== code) : [...prev, code],
    );
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setFormError(null);
    setBudgetError(null);

    const rawBudget = budget.trim();
    let parsedBudget: string | null = null;
    if (rawBudget) {
      if (!/^\d+(?:\.\d{1,2})?$/.test(rawBudget)) {
        setBudgetError('Enter a non-negative amount in INR (up to 2 decimal places).');
        return;
      }
      parsedBudget = rawBudget;
    }

    setSaving(true);
    try {
      const payload: ProfileUpdateRequest = {
        address: address.trim() || null,
        city,
        diet,
        allergens,
        default_budget: parsedBudget,
      };
      if (showFullName) {
        payload.full_name = fullName.trim() || null;
      }
      const updated = await onSave(payload);
      onSaved?.(updated);
    } catch (err) {
      setFormError(
        err instanceof ApiError
          ? err.message
          : 'Could not save preferences right now. Please try again.',
      );
    } finally {
      setSaving(false);
    }
  };

  const dietSection = (
    <section className="space-y-3">
      <div>
        <h3 className="text-[15px] font-bold text-ink">Dietary preference</h3>
        <p className="mt-0.5 text-[13.5px] text-ink-secondary">
          Genie uses this as your default when recommending dishes and checking your cart.
        </p>
      </div>
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        {DIET_OPTIONS.map((opt) => {
          const selected = diet === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              aria-pressed={selected}
              onClick={() => setDiet(opt.value)}
              className={cn(
                'flex cursor-pointer flex-col items-start gap-1 rounded-[14px] border px-3.5 py-3 text-left transition-all duration-150',
                selected
                  ? 'border-brand-600 bg-brand-50 ring-1 ring-brand-200'
                  : 'border-border-strong bg-surface hover:border-stone-400 hover:bg-surface-subtle',
              )}
            >
              <DietaryBadge diet={opt.value} />
              <span className="text-[13px] text-ink-secondary">{opt.description}</span>
            </button>
          );
        })}
      </div>
    </section>
  );

  const allergensSection = (
    <section className="space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-[15px] font-bold text-ink">Ingredients to avoid</h3>
          <p className="mt-0.5 text-[13.5px] text-ink-secondary">
            Separate from your diet preference — dishes tagged with any selected ingredient are
            filtered out automatically.
          </p>
        </div>
        {allergens.length > 0 && (
          <span className="shrink-0 rounded-full bg-danger-soft px-2.5 py-0.5 text-xs font-semibold text-danger tabular-nums">
            {allergens.length} excluded
          </span>
        )}
      </div>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Ingredients to avoid">
        {ALLERGEN_OPTIONS.map((opt) => (
          <PreferenceChip
            key={opt.value}
            label={opt.label}
            tone="danger"
            selected={allergens.includes(opt.value)}
            onToggle={() => toggleAllergen(opt.value)}
          />
        ))}
      </div>
      <div className="flex items-start gap-2 rounded-[12px] border border-amber-200 bg-warning-soft px-3.5 py-2.5 text-[12.5px] leading-snug text-warning">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <p>
          Menu ingredient tags help filter this demo menu only and{' '}
          <strong className="font-semibold">cannot guarantee absence of cross-contamination</strong>{' '}
          in real kitchens.
        </p>
      </div>
    </section>
  );

  const budgetSection = (
    <section className="space-y-3">
      <div>
        <h3 className="text-[15px] font-bold text-ink">Default budget</h3>
        <p className="mt-0.5 text-[13.5px] text-ink-secondary">
          Optional per-order limit in Indian rupees. Listed menu prices are all-inclusive.
        </p>
      </div>
      <div className="max-w-[260px]">
        <TextField
          label="Maximum per order (₹)"
          name="default_budget"
          inputMode="decimal"
          optional
          placeholder="e.g. 500"
          hint="Leave blank for no default budget cap."
          value={budget}
          error={budgetError}
          onChange={(e) => {
            setBudget(e.target.value);
            if (budgetError) setBudgetError(null);
          }}
        />
      </div>
    </section>
  );

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-6">
      {formError && <ErrorBanner title="Could not save preferences" message={formError} />}

      {/* Compact city & diet summary during onboarding (keeps prior selections editable) */}
      {compactSummaryCityDiet && !editingBasics && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[14px] border border-border bg-surface-subtle/60 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2.5 text-[13.5px]">
            <span className="inline-flex items-center gap-1.5 font-semibold text-ink">
              <MapPin className="h-3.5 w-3.5 text-brand-500" aria-hidden="true" />
              {city}
            </span>
            <span className="text-border-strong" aria-hidden="true">
              ·
            </span>
            <DietaryBadge diet={diet} />
          </div>
          <button
            type="button"
            onClick={() => setEditingBasics(true)}
            className="inline-flex cursor-pointer items-center gap-1 rounded-[8px] px-2.5 py-1.5 text-[12.5px] font-semibold text-brand-700 transition-colors hover:bg-brand-50"
          >
            <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
            Edit
          </button>
        </div>
      )}

      {/* Delivery address & optional name / city editing */}
      <section className="space-y-4">
        <div className="flex items-center gap-2">
          <MapPin className="h-4 w-4 text-brand-500" aria-hidden="true" />
          <h3 className="text-[15px] font-bold text-ink">Delivery details</h3>
        </div>
        {(showFullName || editingBasics) && (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            {showFullName && (
              <TextField
                label="Full name"
                name="full_name"
                autoComplete="name"
                optional
                placeholder="e.g. Aarav Nair"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
              />
            )}
            {editingBasics && (
              <SelectField
                label="City"
                name="city"
                value={city}
                onChange={(e) => setCity(e.target.value as CityName)}
                options={SUPPORTED_CITIES.map((c) => ({ value: c, label: c }))}
              />
            )}
          </div>
        )}
        <TextField
          label="Delivery address"
          name="address"
          autoComplete="street-address"
          optional
          placeholder="Street, area, or landmark for simulated delivery"
          hint={
            profile.uses_fallback_coordinates
              ? `Delivery estimates use central ${city}.`
              : 'Used to estimate simulated delivery time.'
          }
          value={address}
          onChange={(e) => setAddress(e.target.value)}
        />
      </section>

      {prioritizeDeliveryAndAllergens ? (
        <>
          <hr className="border-border" />
          {allergensSection}
          <hr className="border-border" />
          {budgetSection}
          {editingBasics && (
            <>
              <hr className="border-border" />
              {dietSection}
            </>
          )}
        </>
      ) : (
        <>
          <hr className="border-border" />
          {dietSection}
          <hr className="border-border" />
          {allergensSection}
          <hr className="border-border" />
          {budgetSection}
        </>
      )}

      <div className="flex flex-wrap items-center justify-end gap-3 pt-2">
        {secondaryAction}
        <Button type="submit" size="lg" loading={saving}>
          {saving ? 'Saving…' : submitLabel}
        </Button>
      </div>
    </form>
  );
}
