export function MfaEnrollmentKey({ secret }: { secret: string }) {
  return (
    <label className="field">
      <span>Ajoutez cette clé dans votre application d’authentification</span>
      <input readOnly value={secret} autoComplete="off" spellCheck={false} />
      <span className="field-hint">
        Dans l’application, choisissez la saisie manuelle, nommez le compte FinFlow et sélectionnez un code basé sur le temps.
      </span>
    </label>
  );
}
