const color = name => 'hsl(var(--' + name + ') / <alpha-value>)'
export default {
  content: ['./src/**/*.tsx'],
  theme: { extend: {
    borderRadius: { card: '12px' },
    colors: {
      foreground: color('fg-primary'), secondary: color('fg-secondary'),
      border: color('border'), base: color('base'), surface: color('surface'),
      bull: color('bull'), bear: color('bear')
    }
  } }
}
