/** @type {import('tailwindcss').Config} */
module.exports = {
    content: ['./templates/**/*.html', './static/js/**/*.js'],
    theme: {
        extend: {
            colors: { gray: { 950: '#030712' } },
        },
    },
    plugins: [],
};
